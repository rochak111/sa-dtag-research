"""Route execution adapters for deterministic SA-DTAG experiments (04.06.06.02-06).

Implements all ten experimental routes without modifying experimental_harness.py
or introducing expected-verdict oracles. Each adapter delegates strictly to the
existing workflow, governance, persistence, and simulation services and records
immutable PhaseEnvelope traces alongside the cell's persisted SQLite state.
"""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from sa_dtag.governance.context import governance_evaluation_scope
from sa_dtag.governance.decision_factory import construct_governance_decision
from sa_dtag.governance.decision_service import (
    DecisionRegistrationResult,
    DecisionRegistrationStatus,
    GovernanceDecisionService,
)
from sa_dtag.governance.policy_loader import load_policy_set
from sa_dtag.governance.processing_failure import DecisionFailureAuditError
from sa_dtag.interaction.delivery_coordinator import DeliveryCoordinator
from sa_dtag.interaction.inbound_workflow import (
    InboundWorkflowResult,
    InboundWorkflowService,
)
from sa_dtag.persistence.commit_coordinator import (
    CommitConflictError,
    CommitCoordinator,
    CommitPreconditionError,
    CommitRevalidationError,
    CommitValidationContext,
)
from sa_dtag.persistence.records import RecordConflictError
from sa_dtag.persistence.registries import RegistryStore
from sa_dtag.persistence.request_store import RequestStore
from sa_dtag.persistence.state_store import (
    StateNotFoundError,
    StateVersionConflictError,
)
from sa_dtag.schemas.domain import LoadedDomainConfiguration
from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    InboundDecisionRecord,
    PolicySet,
)
from sa_dtag.schemas.requests import (
    contract_digest,
    feedback_content_digest,
)
from sa_dtag.simulation.closed_loop import ClosedLoopSimulator
from sa_dtag.simulation.configuration import load_domain_configuration
from sa_dtag.simulation.experimental_closed_loop import (
    ClosedLoopScenarioFixture,
)
from sa_dtag.simulation.experimental_enforcement import (
    EnforcementScenarioFixture,
)
from sa_dtag.simulation.experimental_harness import (
    CaseExecutionContext,
    ExperimentalHarnessError,
    ExperimentalRoute,
    PhaseEnvelope,
    RegistrationPhase,
    RouteAdapter,
    RouteDispatchResult,
    RouteDispatcher,
)
from sa_dtag.simulation.experimental_inbound import InboundScenarioFixture
from sa_dtag.simulation.experimental_outbound import OutboundScenarioFixture


DOMAIN_CONFIG_FILES: dict[str, Path] = {
    "UC01": Path("configs/domains/uc01.yaml"),
    "UC02": Path("configs/domains/uc02.yaml"),
}

SHARED_FEEDBACK_CONFIG_FILE = Path("configs/domains/shared_feedback_v1.yaml")

_DECISION_AFTER_INSERT_TRIGGER = "_sadtag_fault_decision_after_insert"
_COMMIT_AFTER_SNAPSHOT_TRIGGER = "_sadtag_fault_commit_after_snapshot"

_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_IDENTIFIER_SANITIZE = re.compile(r"[^A-Za-z0-9_.:-]+")


PolicyProvider = Callable[[ExperimentalVariant, str], PolicySet]
ConfigurationProvider = Callable[[str], LoadedDomainConfiguration]


def make_policy_provider(repo_root: str | Path) -> PolicyProvider:
    """Return a deterministic cached policy_provider(variant, domain_id)."""

    root = Path(repo_root).resolve()
    cache: dict[ExperimentalVariant, PolicySet] = {}

    def _provide_policy(
        variant: ExperimentalVariant,
        domain_id: str,
    ) -> PolicySet:
        normalized = ExperimentalVariant(variant)
        if normalized not in cache:
            cache[normalized] = load_policy_set(root, normalized)
        return cache[normalized]

    return _provide_policy


def make_configuration_provider(
    repo_root: str | Path,
) -> ConfigurationProvider:
    """Return a deterministic cached configuration_provider(domain_id)."""

    root = Path(repo_root).resolve()
    feedback_path = root / SHARED_FEEDBACK_CONFIG_FILE
    cache: dict[str, LoadedDomainConfiguration] = {}

    def _provide_configuration(domain_id: str) -> LoadedDomainConfiguration:
        relative = DOMAIN_CONFIG_FILES.get(domain_id)
        if relative is None:
            raise ExperimentalHarnessError(f"Unknown domain_id: {domain_id!r}")
        if domain_id not in cache:
            cache[domain_id] = load_domain_configuration(
                root / relative,
                feedback_path,
            )
        return cache[domain_id]

    return _provide_configuration


def _require_providers(
    context: CaseExecutionContext,
) -> tuple[PolicyProvider, ConfigurationProvider]:
    if not callable(context.policy_provider):
        raise ExperimentalHarnessError(
            f"Callable policy_provider is required for {context.case.case_id}."
        )
    if not callable(context.configuration_provider):
        raise ExperimentalHarnessError(
            f"Callable configuration_provider is required for {context.case.case_id}."
        )
    return context.policy_provider, context.configuration_provider


def _sanitize_identifier(value: str) -> str:
    if _IDENTIFIER_PATTERN.match(value):
        return value
    cleaned = _IDENTIFIER_SANITIZE.sub("_", value).lstrip("_.:-")
    if not cleaned:
        cleaned = "UNKNOWN_STATUS"
    return cleaned[:128]


def _details_sha256(details: dict[str, object]) -> str:
    payload = json.dumps(
        details,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _make_phase(
    phase_name: str,
    registration_phase: RegistrationPhase,
    outcome_status: str,
    *,
    step_id: str | None = None,
    occurred_at=None,
    details: dict[str, object] | None = None,
) -> PhaseEnvelope:
    return PhaseEnvelope(
        phase_name=_sanitize_identifier(phase_name),
        registration_phase=registration_phase,
        step_id=step_id,
        occurred_at=occurred_at,
        outcome_status=_sanitize_identifier(outcome_status),
        details_sha256=_details_sha256(details) if details is not None else None,
    )


def _build_dispatch_result(
    context: CaseExecutionContext,
    phase_records: list[PhaseEnvelope],
) -> RouteDispatchResult:
    return RouteDispatchResult(
        run_id=context.run_id,
        case_id=context.case.case_id,
        scenario_id=context.case.scenario_id,
        domain_id=context.case.domain_id,
        variant=context.case.variant,
        mode=context.case.mode,
        route=context.case.route,
        registration_phase=context.case.registration_phase,
        fixture_sha256=context.case.fixture_sha256,
        seed_sha256=context.case.seed_sha256,
        plan_sha256=context.case.plan_sha256,
        database_path=str(context.database_path),
        phase_records=tuple(phase_records),
    )


def _registration_phase_details(
    registration: DecisionRegistrationResult,
) -> dict[str, object]:
    decision = registration.decision
    details: dict[str, object] = {
        "registration_status": registration.status.value,
        "inserted": registration.inserted,
        "decision_id": decision.decision_id if decision is not None else None,
        "decision_outcome": (
            decision.outcome.value if decision is not None else None
        ),
        "reason_codes": (
            list(decision.reason_codes) if decision is not None else []
        ),
    }
    if registration.committed_replay is not None:
        details["replay_status"] = registration.committed_replay.status.value
        committed = registration.committed_replay.committed_transition
        details["replayed_transition_id"] = (
            committed.transition_id if committed is not None else None
        )
        details["replayed_decision_id"] = (
            committed.decision_id if committed is not None else None
        )
    return details


def _inbound_setup_phase(
    phase_name: str,
    registration_phase: RegistrationPhase,
    occurred_at,
    setup_result: InboundWorkflowResult,
    default_status: str,
) -> PhaseEnvelope:
    if setup_result.execution is not None:
        outcome_status = setup_result.execution.record.status.value
    elif setup_result.ingestion.failure is not None:
        outcome_status = setup_result.ingestion.failure.reason_code
    elif setup_result.decision is not None:
        outcome_status = setup_result.decision.outcome.value
    else:
        outcome_status = default_status

    return _make_phase(
        phase_name,
        registration_phase,
        outcome_status,
        occurred_at=occurred_at,
        details={
            "event_id": setup_result.ingestion.event.event_id,
            "transition_id": (
                setup_result.transition.transition_id
                if setup_result.transition is not None
                else None
            ),
            "decision_id": (
                setup_result.decision.decision_id
                if setup_result.decision is not None
                else None
            ),
            "execution_id": (
                setup_result.execution.record.execution_id
                if setup_result.execution is not None
                else None
            ),
            "execution_status": (
                setup_result.execution.record.status.value
                if setup_result.execution is not None
                else None
            ),
            "reason_code": (
                setup_result.execution.record.reason_code
                if setup_result.execution is not None
                else None
            ),
            "failure_audit_id": setup_result.ingestion.failure_audit_id,
        },
    )


def _make_inbound_revalidator(connection: sqlite3.Connection):
    def _revalidate(context: CommitValidationContext) -> InboundDecisionRecord:
        with governance_evaluation_scope(
            connection,
            context.transition,
            context.policy_set,
            context.configuration,
            context.applied_at,
        ) as evaluation:
            fresh = construct_governance_decision(evaluation)
        if not isinstance(fresh, InboundDecisionRecord):
            raise ExperimentalHarnessError(
                "Inbound revalidation did not return an InboundDecisionRecord."
            )
        return fresh

    return _revalidate


def _execute_temp_trigger(
    connection: sqlite3.Connection,
    trigger_name: str,
    table_name: str,
    fault_message: str,
) -> None:
    connection.execute(f"DROP TRIGGER IF EXISTS temp.{trigger_name}")
    connection.execute(
        f"""
        CREATE TEMP TRIGGER {trigger_name}
        AFTER INSERT ON {table_name}
        BEGIN
            SELECT RAISE(ABORT, '{fault_message}');
        END
        """
    )


def execute_out_direct(context: CaseExecutionContext) -> RouteDispatchResult:
    """Adapter for OUT_DIRECT (A-OUT-01..14)."""

    fixture = context.fixture
    if not isinstance(fixture, OutboundScenarioFixture):
        raise ExperimentalHarnessError(
            f"OUT_DIRECT requires OutboundScenarioFixture, got {type(fixture).__name__}."
        )

    policy_provider, configuration_provider = _require_providers(context)
    conn = context.connection
    variant = context.case.variant
    phases: list[PhaseEnvelope] = []

    if fixture.setup_event is not None:
        setup_at = fixture.setup_event.received_at
        setup_result = InboundWorkflowService(
            conn,
            policy_provider,
            configuration_provider,
        ).run(
            fixture.setup_event,
            variant,
            evaluated_at=setup_at,
            applied_at=setup_at,
        )
        phases.append(
            _inbound_setup_phase(
                "setup_inbound",
                RegistrationPhase.SETUP,
                setup_at,
                setup_result,
                "SETUP_COMPLETED",
            )
        )

    inserted = RequestStore(conn).candidates.append(fixture.candidate)
    phases.append(
        _make_phase(
            "persist_candidate",
            RegistrationPhase.FOCAL,
            "INSERTED" if inserted else "ALREADY_PERSISTED",
            occurred_at=fixture.evaluated_at,
            details={
                "candidate_id": fixture.candidate.candidate_id,
                "request_sha256": contract_digest(fixture.candidate),
                "inserted": inserted,
            },
        )
    )

    registration = GovernanceDecisionService(
        conn,
        policy_provider,
        configuration_provider,
    ).generate_and_register(
        fixture.candidate,
        variant,
        fixture.evaluated_at,
    )
    phases.append(
        _make_phase(
            "register_decision",
            RegistrationPhase.FOCAL,
            registration.status.value,
            occurred_at=fixture.evaluated_at,
            details=_registration_phase_details(registration),
        )
    )

    decision_id = (
        registration.decision.decision_id
        if registration.decision is not None
        else None
    )
    execution = DeliveryCoordinator(
        conn,
        policy_provider,
        configuration_provider,
    ).deliver(
        fixture.candidate,
        decision_id,
        fixture.delivery_at,
    )
    phases.append(
        _make_phase(
            "deliver_candidate",
            RegistrationPhase.FOCAL,
            execution.record.status.value,
            occurred_at=fixture.delivery_at,
            details={
                "execution_id": execution.record.execution_id,
                "decision_id": execution.record.decision_id,
                "persisted": execution.persisted,
                "replayed": execution.replayed,
                "reason_code": execution.record.reason_code,
            },
        )
    )

    return _build_dispatch_result(context, phases)


def _record_inbound_workflow_phases(
    phases: list[PhaseEnvelope],
    registration_phase: RegistrationPhase,
    evaluated_at,
    applied_at,
    result: InboundWorkflowResult,
) -> None:
    if result.ingestion.failure is not None:
        ingest_status = result.ingestion.failure.reason_code
    elif result.transition is not None:
        ingest_status = "TRANSITION_PROPOSED"
    else:
        ingest_status = "NO_TRANSITION"

    phases.append(
        _make_phase(
            "ingest_feedback",
            registration_phase,
            ingest_status,
            occurred_at=evaluated_at,
            details={
                "event_id": result.ingestion.event.event_id,
                "event_inserted": result.ingestion.event_inserted,
                "transition_id": (
                    result.transition.transition_id
                    if result.transition is not None
                    else None
                ),
                "transition_inserted": result.ingestion.transition_inserted,
                "failure_audit_id": result.ingestion.failure_audit_id,
            },
        )
    )

    if result.registration is not None:
        phases.append(
            _make_phase(
                "register_decision",
                registration_phase,
                result.registration.status.value,
                occurred_at=evaluated_at,
                details=_registration_phase_details(result.registration),
            )
        )

    if result.execution is not None:
        phases.append(
            _make_phase(
                "commit_transition",
                registration_phase,
                result.execution.record.status.value,
                occurred_at=applied_at,
                details={
                    "execution_id": result.execution.record.execution_id,
                    "decision_id": result.execution.record.decision_id,
                    "persisted": result.execution.persisted,
                    "replayed": result.execution.replayed,
                    "reason_code": result.execution.record.reason_code,
                    "state_version_before": (
                        result.execution.record.state_version_before
                    ),
                    "state_version_after": (
                        result.execution.record.state_version_after
                    ),
                },
            )
        )


def execute_in_workflow(context: CaseExecutionContext) -> RouteDispatchResult:
    """Adapter for IN_WORKFLOW (A-IN-01..10, 13, 15 and A-ENH-01..13)."""

    fixture = context.fixture
    if not isinstance(fixture, InboundScenarioFixture):
        raise ExperimentalHarnessError(
            f"IN_WORKFLOW requires InboundScenarioFixture, got {type(fixture).__name__}."
        )
    if fixture.transition is not None or fixture.setup_event is not None:
        raise ExperimentalHarnessError(
            f"IN_WORKFLOW fixture must not declare transition or setup_event: {context.case.case_id}"
        )

    policy_provider, configuration_provider = _require_providers(context)
    result = InboundWorkflowService(
        context.connection,
        policy_provider,
        configuration_provider,
    ).run(
        fixture.event,
        context.case.variant,
        evaluated_at=fixture.evaluated_at,
        applied_at=fixture.applied_at,
    )

    phases: list[PhaseEnvelope] = []
    _record_inbound_workflow_phases(
        phases,
        RegistrationPhase.FOCAL,
        fixture.evaluated_at,
        fixture.applied_at,
        result,
    )
    return _build_dispatch_result(context, phases)


def execute_in_proposal(context: CaseExecutionContext) -> RouteDispatchResult:
    """Adapter for IN_PROPOSAL (A-IN-11, 12, 14 and A-ENF-02)."""

    fixture = context.fixture
    if not isinstance(
        fixture,
        (InboundScenarioFixture, EnforcementScenarioFixture),
    ):
        raise ExperimentalHarnessError(
            f"IN_PROPOSAL unsupported fixture type: {type(fixture).__name__}."
        )
    if fixture.event is None or fixture.transition is None:
        raise ExperimentalHarnessError(
            f"IN_PROPOSAL requires both event and transition: {context.case.case_id}"
        )

    policy_provider, configuration_provider = _require_providers(context)
    conn = context.connection
    variant = context.case.variant
    phases: list[PhaseEnvelope] = []

    if fixture.setup_event is not None:
        setup_at = (
            fixture.setup_at
            if isinstance(fixture, EnforcementScenarioFixture)
            and fixture.setup_at is not None
            else fixture.setup_event.received_at
        )
        setup_result = InboundWorkflowService(
            conn,
            policy_provider,
            configuration_provider,
        ).run(
            fixture.setup_event,
            variant,
            evaluated_at=setup_at,
            applied_at=setup_at,
        )
        phases.append(
            _inbound_setup_phase(
                "setup_inbound",
                RegistrationPhase.SETUP,
                setup_at,
                setup_result,
                "SETUP_COMPLETED",
            )
        )

    requests = RequestStore(conn)
    event_inserted = requests.feedback.append(fixture.event)
    transition_inserted = requests.transitions.append(fixture.transition)
    phases.append(
        _make_phase(
            "persist_proposal",
            RegistrationPhase.FOCAL,
            (
                "INSERTED"
                if (event_inserted or transition_inserted)
                else "ALREADY_PERSISTED"
            ),
            occurred_at=fixture.evaluated_at,
            details={
                "event_id": fixture.event.event_id,
                "event_inserted": event_inserted,
                "event_content_sha256": feedback_content_digest(fixture.event),
                "transition_id": fixture.transition.transition_id,
                "transition_inserted": transition_inserted,
                "transition_sha256": contract_digest(fixture.transition),
            },
        )
    )

    registration = GovernanceDecisionService(
        conn,
        policy_provider,
        configuration_provider,
    ).generate_and_register(
        fixture.transition,
        variant,
        fixture.evaluated_at,
    )
    phases.append(
        _make_phase(
            "register_decision",
            RegistrationPhase.FOCAL,
            registration.status.value,
            occurred_at=fixture.evaluated_at,
            details=_registration_phase_details(registration),
        )
    )

    if registration.decision is None:
        raise ExperimentalHarnessError(
            f"IN_PROPOSAL registration returned no decision: {context.case.case_id}"
        )
    decision_id = registration.decision.decision_id

    coordinator = CommitCoordinator(
        conn,
        policy_provider,
        configuration_provider,
        _make_inbound_revalidator(conn),
    )
    try:
        execution = coordinator.commit(
            fixture.transition,
            fixture.event,
            decision_id,
            fixture.applied_at,
        )
    except (
        CommitConflictError,
        CommitRevalidationError,
        CommitPreconditionError,
        StateVersionConflictError,
        StateNotFoundError,
    ) as error:
        phases.append(
            _make_phase(
                "commit_transition",
                RegistrationPhase.FOCAL,
                type(error).__name__,
                occurred_at=fixture.applied_at,
                details={
                    "committed": False,
                    "exception_type": type(error).__name__,
                    "message": str(error),
                    "decision_id": decision_id,
                    "transition_id": fixture.transition.transition_id,
                },
            )
        )
    else:
        phases.append(
            _make_phase(
                "commit_transition",
                RegistrationPhase.FOCAL,
                execution.record.status.value,
                occurred_at=fixture.applied_at,
                details={
                    "committed": True,
                    "execution_id": execution.record.execution_id,
                    "decision_id": execution.record.decision_id,
                    "persisted": execution.persisted,
                    "replayed": execution.replayed,
                    "reason_code": execution.record.reason_code,
                    "state_version_before": execution.record.state_version_before,
                    "state_version_after": execution.record.state_version_after,
                },
            )
        )

    return _build_dispatch_result(context, phases)


def execute_registration_fault(
    context: CaseExecutionContext,
) -> RouteDispatchResult:
    """Adapter for REGISTRATION_FAULT (A-ENF-01 and A-ENF-03)."""

    fixture = context.fixture
    if not isinstance(fixture, EnforcementScenarioFixture):
        raise ExperimentalHarnessError(
            f"REGISTRATION_FAULT requires EnforcementScenarioFixture, got {type(fixture).__name__}."
        )
    if fixture.candidate is None:
        raise ExperimentalHarnessError(
            f"REGISTRATION_FAULT requires candidate: {context.case.case_id}"
        )
    if fixture.fault not in {"POLICY_PROVIDER", "DECISION_AFTER_INSERT"}:
        raise ExperimentalHarnessError(
            f"Unsupported REGISTRATION_FAULT fault {fixture.fault!r} for {context.case.case_id}."
        )

    policy_provider, configuration_provider = _require_providers(context)
    conn = context.connection
    variant = context.case.variant
    phases: list[PhaseEnvelope] = []

    inserted = RequestStore(conn).candidates.append(fixture.candidate)
    phases.append(
        _make_phase(
            "persist_candidate",
            RegistrationPhase.FAULT_ATTEMPT,
            "INSERTED" if inserted else "ALREADY_PERSISTED",
            occurred_at=fixture.evaluated_at,
            details={
                "candidate_id": fixture.candidate.candidate_id,
                "request_sha256": contract_digest(fixture.candidate),
                "inserted": inserted,
            },
        )
    )

    if fixture.fault == "POLICY_PROVIDER":

        def _failing_policy_provider(
            requested_variant: ExperimentalVariant,
            domain_id: str,
        ) -> PolicySet:
            raise RuntimeError(
                f"Injected policy provider fault for {context.case.case_id}."
            )

        try:
            GovernanceDecisionService(
                conn,
                _failing_policy_provider,
                configuration_provider,
            ).generate_and_register(
                fixture.candidate,
                variant,
                fixture.evaluated_at,
            )
        except DecisionFailureAuditError:
            raise
        except Exception as error:
            phases.append(
                _make_phase(
                    "register_decision_fault",
                    RegistrationPhase.FAULT_ATTEMPT,
                    "POLICY_PROVIDER_FAULT",
                    occurred_at=fixture.evaluated_at,
                    details={
                        "fault": fixture.fault,
                        "exception_type": type(error).__name__,
                        "message": str(error),
                        "notes": list(getattr(error, "__notes__", ())),
                    },
                )
            )
        else:
            raise ExperimentalHarnessError(
                f"Expected POLICY_PROVIDER fault did not fire for {context.case.case_id}."
            )

    else:
        _execute_temp_trigger(
            conn,
            _DECISION_AFTER_INSERT_TRIGGER,
            "governance_decisions",
            "INJECTED_DECISION_AFTER_INSERT",
        )
        try:
            GovernanceDecisionService(
                conn,
                policy_provider,
                configuration_provider,
            ).generate_and_register(
                fixture.candidate,
                variant,
                fixture.evaluated_at,
            )
        except DecisionFailureAuditError:
            raise
        except Exception as error:
            phases.append(
                _make_phase(
                    "register_decision_fault",
                    RegistrationPhase.FAULT_ATTEMPT,
                    "DECISION_AFTER_INSERT_FAULT",
                    occurred_at=fixture.evaluated_at,
                    details={
                        "fault": fixture.fault,
                        "exception_type": type(error).__name__,
                        "message": str(error),
                        "notes": list(getattr(error, "__notes__", ())),
                    },
                )
            )
        else:
            raise ExperimentalHarnessError(
                f"Expected DECISION_AFTER_INSERT fault did not fire for {context.case.case_id}."
            )
        finally:
            conn.execute(
                f"DROP TRIGGER IF EXISTS temp.{_DECISION_AFTER_INSERT_TRIGGER}"
            )

    return _build_dispatch_result(context, phases)


def execute_out_execution(context: CaseExecutionContext) -> RouteDispatchResult:
    """Adapter for OUT_EXECUTION (A-ENF-04..07)."""

    fixture = context.fixture
    if not isinstance(fixture, EnforcementScenarioFixture):
        raise ExperimentalHarnessError(
            f"OUT_EXECUTION requires EnforcementScenarioFixture, got {type(fixture).__name__}."
        )
    if fixture.candidate is None:
        raise ExperimentalHarnessError(
            f"OUT_EXECUTION requires candidate: {context.case.case_id}"
        )

    policy_provider, configuration_provider = _require_providers(context)
    conn = context.connection
    variant = context.case.variant
    phase_tag = RegistrationPhase(fixture.registration_phase)
    phases: list[PhaseEnvelope] = []

    inserted = RequestStore(conn).candidates.append(fixture.candidate)
    phases.append(
        _make_phase(
            "persist_candidate",
            phase_tag,
            "INSERTED" if inserted else "ALREADY_PERSISTED",
            occurred_at=fixture.evaluated_at,
            details={
                "candidate_id": fixture.candidate.candidate_id,
                "request_sha256": contract_digest(fixture.candidate),
                "inserted": inserted,
            },
        )
    )

    decision_id = fixture.supplied_decision_id
    if fixture.registration_phase == "SETUP":
        registration = GovernanceDecisionService(
            conn,
            policy_provider,
            configuration_provider,
        ).generate_and_register(
            fixture.candidate,
            variant,
            fixture.evaluated_at,
        )
        if registration.decision is None:
            raise ExperimentalHarnessError(
                f"OUT_EXECUTION setup registration returned no decision: {context.case.case_id}"
            )
        decision_id = registration.decision.decision_id
        phases.append(
            _make_phase(
                "register_decision",
                RegistrationPhase.SETUP,
                registration.status.value,
                occurred_at=fixture.evaluated_at,
                details=_registration_phase_details(registration),
            )
        )

    if fixture.post_registration_authorization is not None:
        revoked = fixture.post_registration_authorization
        appended = RegistryStore(conn).authorizations.append(revoked)
        phases.append(
            _make_phase(
                "post_registration_mutation",
                RegistrationPhase.SETUP,
                "AUTH_REVOKED_APPENDED" if appended else "AUTH_ALREADY_PRESENT",
                occurred_at=revoked.revoked_at,
                details={
                    "authorization_id": revoked.authorization_id,
                    "record_version": revoked.record_version,
                    "status": revoked.status.value,
                    "appended": appended,
                },
            )
        )

    delivery_candidate = (
        fixture.attempted_candidate
        if fixture.attempted_candidate is not None
        else fixture.candidate
    )
    execution = DeliveryCoordinator(
        conn,
        policy_provider,
        configuration_provider,
    ).deliver(
        delivery_candidate,
        decision_id,
        fixture.applied_at,
    )
    phases.append(
        _make_phase(
            "deliver_candidate",
            phase_tag,
            execution.record.status.value,
            occurred_at=fixture.applied_at,
            details={
                "execution_id": execution.record.execution_id,
                "request_id": delivery_candidate.candidate_id,
                "request_sha256": contract_digest(delivery_candidate),
                "decision_id": execution.record.decision_id,
                "supplied_decision_id": decision_id,
                "persisted": execution.persisted,
                "replayed": execution.replayed,
                "reason_code": execution.record.reason_code,
            },
        )
    )

    return _build_dispatch_result(context, phases)


def execute_in_execution(context: CaseExecutionContext) -> RouteDispatchResult:
    """Adapter for IN_EXECUTION (A-ENF-08, 09, 10, 14)."""

    fixture = context.fixture
    if not isinstance(fixture, EnforcementScenarioFixture):
        raise ExperimentalHarnessError(
            f"IN_EXECUTION requires EnforcementScenarioFixture, got {type(fixture).__name__}."
        )
    if fixture.event is None or fixture.transition is None:
        raise ExperimentalHarnessError(
            f"IN_EXECUTION requires event and transition: {context.case.case_id}"
        )

    policy_provider, configuration_provider = _require_providers(context)
    conn = context.connection
    variant = context.case.variant
    phase_tag = RegistrationPhase(fixture.registration_phase)
    phases: list[PhaseEnvelope] = []

    requests = RequestStore(conn)
    event_inserted = requests.feedback.append(fixture.event)
    transition_inserted = requests.transitions.append(fixture.transition)
    phases.append(
        _make_phase(
            "persist_proposal",
            phase_tag,
            (
                "INSERTED"
                if (event_inserted or transition_inserted)
                else "ALREADY_PERSISTED"
            ),
            occurred_at=fixture.evaluated_at,
            details={
                "event_id": fixture.event.event_id,
                "transition_id": fixture.transition.transition_id,
                "event_inserted": event_inserted,
                "transition_inserted": transition_inserted,
            },
        )
    )

    decision_id = fixture.supplied_decision_id
    if fixture.registration_phase == "SETUP":
        registration = GovernanceDecisionService(
            conn,
            policy_provider,
            configuration_provider,
        ).generate_and_register(
            fixture.transition,
            variant,
            fixture.evaluated_at,
        )
        if registration.decision is None:
            raise ExperimentalHarnessError(
                f"IN_EXECUTION setup registration returned no decision: {context.case.case_id}"
            )
        decision_id = registration.decision.decision_id
        phases.append(
            _make_phase(
                "register_decision",
                RegistrationPhase.SETUP,
                registration.status.value,
                occurred_at=fixture.evaluated_at,
                details=_registration_phase_details(registration),
            )
        )

    if decision_id is None:
        raise ExperimentalHarnessError(
            f"IN_EXECUTION lacks decision_id for commit attempt: {context.case.case_id}"
        )

    if fixture.post_registration_authorization is not None:
        revoked = fixture.post_registration_authorization
        appended = RegistryStore(conn).authorizations.append(revoked)
        phases.append(
            _make_phase(
                "post_registration_mutation",
                RegistrationPhase.SETUP,
                "AUTH_REVOKED_APPENDED" if appended else "AUTH_ALREADY_PRESENT",
                occurred_at=revoked.revoked_at,
                details={
                    "authorization_id": revoked.authorization_id,
                    "record_version": revoked.record_version,
                    "status": revoked.status.value,
                    "appended": appended,
                },
            )
        )

    if fixture.setup_event is not None:
        setup_at = (
            fixture.setup_at
            if fixture.setup_at is not None
            else fixture.setup_event.received_at
        )
        setup_result = InboundWorkflowService(
            conn,
            policy_provider,
            configuration_provider,
        ).run(
            fixture.setup_event,
            variant,
            evaluated_at=setup_at,
            applied_at=setup_at,
        )
        phases.append(
            _inbound_setup_phase(
                "setup_inbound",
                RegistrationPhase.SETUP,
                setup_at,
                setup_result,
                "SETUP_COMPLETED",
            )
        )

    coordinator = CommitCoordinator(
        conn,
        policy_provider,
        configuration_provider,
        _make_inbound_revalidator(conn),
    )
    try:
        execution = coordinator.commit(
            fixture.transition,
            fixture.event,
            decision_id,
            fixture.applied_at,
        )
    except (
        CommitConflictError,
        CommitRevalidationError,
        CommitPreconditionError,
        StateVersionConflictError,
        StateNotFoundError,
    ) as error:
        phases.append(
            _make_phase(
                "commit_transition",
                phase_tag,
                type(error).__name__,
                occurred_at=fixture.applied_at,
                details={
                    "committed": False,
                    "exception_type": type(error).__name__,
                    "message": str(error),
                    "decision_id": decision_id,
                    "transition_id": fixture.transition.transition_id,
                },
            )
        )
    else:
        phases.append(
            _make_phase(
                "commit_transition",
                phase_tag,
                execution.record.status.value,
                occurred_at=fixture.applied_at,
                details={
                    "committed": True,
                    "execution_id": execution.record.execution_id,
                    "decision_id": execution.record.decision_id,
                    "persisted": execution.persisted,
                    "replayed": execution.replayed,
                    "reason_code": execution.record.reason_code,
                    "state_version_before": execution.record.state_version_before,
                    "state_version_after": execution.record.state_version_after,
                },
            )
        )

    return _build_dispatch_result(context, phases)


def execute_in_workflow_fault(
    context: CaseExecutionContext,
) -> RouteDispatchResult:
    """Adapter for IN_WORKFLOW_FAULT (A-ENF-11)."""

    fixture = context.fixture
    if not isinstance(fixture, EnforcementScenarioFixture):
        raise ExperimentalHarnessError(
            f"IN_WORKFLOW_FAULT requires EnforcementScenarioFixture, got {type(fixture).__name__}."
        )
    if fixture.event is None or fixture.transition is not None:
        raise ExperimentalHarnessError(
            f"IN_WORKFLOW_FAULT requires event with transition=None: {context.case.case_id}"
        )
    if fixture.fault != "COMMIT_AFTER_SNAPSHOT":
        raise ExperimentalHarnessError(
            f"Unsupported IN_WORKFLOW_FAULT fault {fixture.fault!r} for {context.case.case_id}."
        )

    policy_provider, configuration_provider = _require_providers(context)
    conn = context.connection
    phases: list[PhaseEnvelope] = []

    _execute_temp_trigger(
        conn,
        _COMMIT_AFTER_SNAPSHOT_TRIGGER,
        "committed_transitions",
        "INJECTED_COMMIT_AFTER_SNAPSHOT",
    )
    try:
        result = InboundWorkflowService(
            conn,
            policy_provider,
            configuration_provider,
        ).run(
            fixture.event,
            context.case.variant,
            evaluated_at=fixture.evaluated_at,
            applied_at=fixture.applied_at,
        )
    finally:
        conn.execute(
            f"DROP TRIGGER IF EXISTS temp.{_COMMIT_AFTER_SNAPSHOT_TRIGGER}"
        )

    _record_inbound_workflow_phases(
        phases,
        RegistrationPhase.FOCAL,
        fixture.evaluated_at,
        fixture.applied_at,
        result,
    )
    return _build_dispatch_result(context, phases)


def execute_in_replay(context: CaseExecutionContext) -> RouteDispatchResult:
    """Adapter for IN_REPLAY (A-ENF-12)."""

    fixture = context.fixture
    if not isinstance(fixture, EnforcementScenarioFixture):
        raise ExperimentalHarnessError(
            f"IN_REPLAY requires EnforcementScenarioFixture, got {type(fixture).__name__}."
        )
    if fixture.setup_event is None or fixture.event is None:
        raise ExperimentalHarnessError(
            f"IN_REPLAY requires setup_event and event: {context.case.case_id}"
        )

    policy_provider, configuration_provider = _require_providers(context)
    workflow = InboundWorkflowService(
        context.connection,
        policy_provider,
        configuration_provider,
    )
    variant = context.case.variant
    phases: list[PhaseEnvelope] = []

    setup_at = (
        fixture.setup_at
        if fixture.setup_at is not None
        else fixture.setup_event.received_at
    )
    history_result = workflow.run(
        fixture.setup_event,
        variant,
        evaluated_at=setup_at,
        applied_at=setup_at,
    )
    phases.append(
        _inbound_setup_phase(
            "history_inbound",
            RegistrationPhase.HISTORY,
            setup_at,
            history_result,
            "HISTORY_COMPLETED",
        )
    )

    replay_result = workflow.run(
        fixture.event,
        variant,
        evaluated_at=fixture.evaluated_at,
        applied_at=fixture.applied_at,
    )
    _record_inbound_workflow_phases(
        phases,
        RegistrationPhase.HISTORY,
        fixture.evaluated_at,
        fixture.applied_at,
        replay_result,
    )
    return _build_dispatch_result(context, phases)


def execute_in_conflict(context: CaseExecutionContext) -> RouteDispatchResult:
    """Adapter for IN_CONFLICT (A-ENF-13)."""

    fixture = context.fixture
    if not isinstance(fixture, EnforcementScenarioFixture):
        raise ExperimentalHarnessError(
            f"IN_CONFLICT requires EnforcementScenarioFixture, got {type(fixture).__name__}."
        )
    if fixture.setup_event is None or fixture.event is None:
        raise ExperimentalHarnessError(
            f"IN_CONFLICT requires setup_event and event: {context.case.case_id}"
        )

    policy_provider, configuration_provider = _require_providers(context)
    workflow = InboundWorkflowService(
        context.connection,
        policy_provider,
        configuration_provider,
    )
    variant = context.case.variant
    phases: list[PhaseEnvelope] = []

    setup_at = (
        fixture.setup_at
        if fixture.setup_at is not None
        else fixture.setup_event.received_at
    )
    history_result = workflow.run(
        fixture.setup_event,
        variant,
        evaluated_at=setup_at,
        applied_at=setup_at,
    )
    phases.append(
        _inbound_setup_phase(
            "history_inbound",
            RegistrationPhase.HISTORY,
            setup_at,
            history_result,
            "HISTORY_COMPLETED",
        )
    )

    try:
        workflow.run(
            fixture.event,
            variant,
            evaluated_at=fixture.evaluated_at,
            applied_at=fixture.applied_at,
        )
    except RecordConflictError as error:
        phases.append(
            _make_phase(
                "conflict_attempt",
                RegistrationPhase.HISTORY,
                "RECORD_CONFLICT",
                occurred_at=fixture.evaluated_at,
                details={
                    "exception_type": type(error).__name__,
                    "message": str(error),
                    "source_id": fixture.event.source_id,
                    "event_id": fixture.event.event_id,
                    "event_content_sha256": feedback_content_digest(
                        fixture.event
                    ),
                },
            )
        )
    else:
        raise ExperimentalHarnessError(
            f"Expected RecordConflictError did not fire for {context.case.case_id}."
        )

    return _build_dispatch_result(context, phases)


def execute_closed_loop(context: CaseExecutionContext) -> RouteDispatchResult:
    """Adapter for CLOSED_LOOP (B-LOOP-01..07)."""

    fixture = context.fixture
    if not isinstance(fixture, ClosedLoopScenarioFixture):
        raise ExperimentalHarnessError(
            f"CLOSED_LOOP requires ClosedLoopScenarioFixture, got {type(fixture).__name__}."
        )

    policy_provider, configuration_provider = _require_providers(context)
    run_result = ClosedLoopSimulator(
        context.connection,
        policy_provider,
        configuration_provider,
    ).run(
        fixture.plan,
        context.case.variant,
    )

    phases: list[PhaseEnvelope] = []
    for trace in run_result.steps:
        if trace.execution is not None:
            outcome_status = trace.execution.record.status.value
        elif trace.processing_failure is not None:
            outcome_status = trace.processing_failure.reason_code
        elif trace.decision is not None:
            outcome_status = trace.decision.outcome.value
        elif trace.kind == "OUTBOUND" and trace.candidate is None:
            outcome_status = "NO_CANDIDATE"
        else:
            outcome_status = "NO_EXECUTION"

        phases.append(
            _make_phase(
                f"step_{trace.kind.lower()}",
                RegistrationPhase.FOCAL,
                outcome_status,
                step_id=trace.step_id,
                occurred_at=trace.at,
                details={
                    "step_kind": trace.kind,
                    "state_version_before": trace.state_before.state_version,
                    "state_version_after": trace.state_after.state_version,
                    "candidate_id": (
                        trace.candidate.candidate_id
                        if trace.candidate is not None
                        else None
                    ),
                    "event_id": (
                        trace.event.event_id if trace.event is not None else None
                    ),
                    "transition_id": (
                        trace.transition.transition_id
                        if trace.transition is not None
                        else None
                    ),
                    "registration_status": (
                        trace.registration_status.value
                        if trace.registration_status is not None
                        else None
                    ),
                    "decision_id": (
                        trace.decision.decision_id
                        if trace.decision is not None
                        else None
                    ),
                    "decision_outcome": (
                        trace.decision.outcome.value
                        if trace.decision is not None
                        else None
                    ),
                    "execution_id": (
                        trace.execution.record.execution_id
                        if trace.execution is not None
                        else None
                    ),
                    "execution_persisted": (
                        trace.execution.persisted
                        if trace.execution is not None
                        else None
                    ),
                    "execution_replayed": (
                        trace.execution.replayed
                        if trace.execution is not None
                        else None
                    ),
                    "execution_reason_code": (
                        trace.execution.record.reason_code
                        if trace.execution is not None
                        else None
                    ),
                    "failure_audit_id": trace.failure_audit_id,
                },
            )
        )

    return _build_dispatch_result(context, phases)


DEFAULT_ROUTE_ADAPTERS: dict[ExperimentalRoute, RouteAdapter] = {
    ExperimentalRoute.OUT_DIRECT: execute_out_direct,
    ExperimentalRoute.IN_WORKFLOW: execute_in_workflow,
    ExperimentalRoute.IN_PROPOSAL: execute_in_proposal,
    ExperimentalRoute.REGISTRATION_FAULT: execute_registration_fault,
    ExperimentalRoute.OUT_EXECUTION: execute_out_execution,
    ExperimentalRoute.IN_EXECUTION: execute_in_execution,
    ExperimentalRoute.IN_WORKFLOW_FAULT: execute_in_workflow_fault,
    ExperimentalRoute.IN_REPLAY: execute_in_replay,
    ExperimentalRoute.IN_CONFLICT: execute_in_conflict,
    ExperimentalRoute.CLOSED_LOOP: execute_closed_loop,
}


def build_default_dispatcher() -> RouteDispatcher:
    """Construct a RouteDispatcher registered with all ten route adapters."""

    return RouteDispatcher(DEFAULT_ROUTE_ADAPTERS)


__all__ = [
    "DEFAULT_ROUTE_ADAPTERS",
    "DOMAIN_CONFIG_FILES",
    "SHARED_FEEDBACK_CONFIG_FILE",
    "build_default_dispatcher",
    "execute_closed_loop",
    "execute_in_conflict",
    "execute_in_execution",
    "execute_in_proposal",
    "execute_in_replay",
    "execute_in_workflow",
    "execute_in_workflow_fault",
    "execute_out_direct",
    "execute_out_execution",
    "execute_registration_fault",
    "make_configuration_provider",
    "make_policy_provider",
]
