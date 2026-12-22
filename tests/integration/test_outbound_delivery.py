"""Formative verification of protected simulated delivery."""

import json

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sa_dtag.gamification.candidate_generation import (
    CandidateGenerationService,
    build_candidate,
)

from sa_dtag.governance.decision_service import (
    GovernanceDecisionService,
)

from sa_dtag.governance.policy_loader import load_policy_set

from sa_dtag.interaction.delivery_coordinator import (
    DeliveryCoordinator,
)

from sa_dtag.persistence.database import (
    connect_database,
    write_transaction,
)

from sa_dtag.persistence.execution_store import (
    AuditStore,
    ExecutionStore,
)

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.personalization.knowledge_based import (
    PersonalizationContext,
)

from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    SourceRecord,
    EvidenceRecord,
    VerificationRecord,
)

from sa_dtag.schemas.common import OutboundDecision

from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    ExecutionStatus,
)

from sa_dtag.schemas.state import DigitalTwinState

from sa_dtag.simulation.configuration import (
    load_domain_configuration,
)


ROOT = Path(__file__).resolve().parents[2]

DATASET = (
    ROOT / "datasets/synthetic/generated/v1"
)

NOW = datetime(
    2026, 1, 1, 12, 0,
    tzinfo=timezone.utc,
)


def records(filename, model):

    return [
        model.model_validate(item)
        for item in json.loads(
            (DATASET / filename).read_text()
        )
    ]


def policy_provider(variant, domain_id):

    return load_policy_set(ROOT, variant)


def configuration_provider(domain_id):

    return load_domain_configuration(
        ROOT / "configs/domains"
        / f"{domain_id.lower()}.yaml",

        ROOT / "configs/domains/shared_feedback_v1.yaml",
    )


@pytest.fixture(params=["UC01", "UC02"])
def domain_id(request):
    return request.param


@pytest.fixture(params=list(ExperimentalVariant))
def variant(request):
    return request.param


@pytest.fixture
def connection(tmp_path):

    db = connect_database(
        tmp_path / "delivery.sqlite3"
    )

    initialize_schema(db)

    registries = RegistryStore(db)

    with write_transaction(db):

        for filename, model, repository in (
            (
                "sources.json",
                SourceRecord,
                registries.sources,
            ),
            (
                "authorizations.json",
                AuthorizationRecord,
                registries.authorizations,
            ),
            (
                "evidence.json",
                EvidenceRecord,
                registries.evidence,
            ),
            (
                "verification.json",
                VerificationRecord,
                registries.verification,
            ),
        ):

            for record in records(filename, model):

                repository.append_in_transaction(
                    record
                )

    states = DigitalTwinStateStore(db)

    for state in records(
        "initial_states.json",
        DigitalTwinState,
    ):

        states.initialize(state)

    try:

        yield db

    finally:

        db.close()


@pytest.fixture
def context(connection, domain_id):

    state = DigitalTwinStateStore(
        connection
    ).get_current(
        f"{domain_id}-P001",
        domain_id,
    )

    return PersonalizationContext.from_state(state)


@pytest.fixture
def coordinator(connection):

    return DeliveryCoordinator(
        connection,
        policy_provider,
        configuration_provider,
    )


def register_decision(
    connection,
    candidate,
    variant,
    evaluated_at=NOW,
):

    RequestStore(connection).candidates.append(
        candidate
    )

    service = GovernanceDecisionService(
        connection,
        policy_provider,
        configuration_provider,
    )

    result = service.generate_and_register(
        candidate,
        variant,
        evaluated_at,
    )

    assert result.decision is not None

    return result.decision


@pytest.fixture
def approved(
    connection, context, domain_id, variant,
):

    candidate = CandidateGenerationService().generate(
        context,
        configuration_provider(domain_id),
        source_id=f"{domain_id}-PERSONALIZER",
        created_at=NOW,
    )

    assert candidate is not None

    decision = register_decision(
        connection, candidate, variant,
    )

    assert decision.outcome == OutboundDecision.APPROVE

    return candidate, decision


def success_count(connection):

    return connection.execute(
        """
        SELECT COUNT(*)
        FROM execution_records
        WHERE status = 'DELIVERED'
        """
    ).fetchone()[0]


def test_successful_delivery(
    connection, coordinator, approved,
):

    candidate, decision = approved

    states = DigitalTwinStateStore(connection)

    before = states.get_current(
        candidate.patient_id, candidate.domain_id,
    )

    result = coordinator.deliver(
        candidate, decision.decision_id, NOW,
    )

    assert result.record.status == ExecutionStatus.DELIVERED
    assert result.persisted
    assert not result.replayed

    assert success_count(connection) == 1

    assert ExecutionStore(connection).get(
        result.record.execution_id
    ) == result.record

    assert AuditStore(connection).count() == 1

    after = states.get_current(
        candidate.patient_id, candidate.domain_id,
    )

    assert before == after


def test_successful_delivery_replay(
    connection, coordinator, approved,
):

    candidate, decision = approved

    first = coordinator.deliver(
        candidate, decision.decision_id, NOW,
    )

    second = coordinator.deliver(
        candidate, decision.decision_id,
        NOW + timedelta(seconds=1),
    )

    assert second.replayed
    assert second.record == first.record

    assert success_count(connection) == 1

    assert AuditStore(connection).count() == 1


def test_modified_candidate_blocked(
    connection, coordinator, approved,
):

    candidate, decision = approved

    changed_activity = candidate.activity.model_copy(
        update={"message": "Modified activity message"}
    )

    changed = candidate.model_copy(
        update={"activity": changed_activity}
    )

    result = coordinator.deliver(
        changed, decision.decision_id, NOW,
    )

    assert result.record.status == ExecutionStatus.BLOCKED
    assert not result.persisted

    assert success_count(connection) == 0


def test_unknown_decision_blocked(
    connection, coordinator, approved,
):

    candidate, _ = approved

    result = coordinator.deliver(
        candidate, "UNKNOWN-DECISION", NOW,
    )

    assert result.record.status == ExecutionStatus.BLOCKED
    assert result.persisted

    assert result.record.decision_id is None

    assert success_count(connection) == 0


def test_expired_decision_requires_reevaluation(
    connection, coordinator, approved,
):

    candidate, decision = approved

    result = coordinator.deliver(
        candidate,
        decision.decision_id,
        decision.valid_until,
    )

    assert result.record.status == (
        ExecutionStatus.REEVALUATION_REQUIRED
    )

    assert success_count(connection) == 0


def test_delivery_before_decision_time(
    connection, coordinator, approved,
):

    candidate, decision = approved

    result = coordinator.deliver(
        candidate,
        decision.decision_id,
        decision.evaluated_at - timedelta(seconds=1),
    )

    assert result.record.status == (
        ExecutionStatus.REEVALUATION_REQUIRED
    )

    assert success_count(connection) == 0


def test_registry_version_change_requires_reevaluation(
    connection, coordinator, approved,
):

    candidate, decision = approved

    sources = RegistryStore(connection).sources

    source = sources.get_latest(
        candidate.source_id
    )

    revised = source.model_copy(
        update={
            "record_version": source.record_version + 1,
        }
    )

    sources.append(revised)

    result = coordinator.deliver(
        candidate, decision.decision_id, NOW,
    )

    assert result.record.status == (
        ExecutionStatus.REEVALUATION_REQUIRED
    )

    assert success_count(connection) == 0


def test_policy_change_requires_reevaluation(
    connection, coordinator, approved,
):

    candidate, decision = approved

    def changed_policy(variant, domain_id):

        return policy_provider(
            variant, domain_id,
        ).model_copy(
            update={"policy_set_version": "v2"}
        )

    coordinator.policy_provider = changed_policy

    result = coordinator.deliver(
        candidate, decision.decision_id, NOW,
    )

    assert result.record.status == (
        ExecutionStatus.REEVALUATION_REQUIRED
    )

    assert success_count(connection) == 0


def test_non_authorizing_decision_blocked(
    connection, coordinator, context,
    domain_id, variant,
):

    candidate = build_candidate(
        context,
        configuration_provider(domain_id),
        activity_id=f"{domain_id}-REM-001",
        source_id=f"{domain_id}-PERSONALIZER",
        created_at=NOW,
    )

    decision = register_decision(
        connection, candidate, variant,
    )

    assert decision.outcome != OutboundDecision.APPROVE

    result = coordinator.deliver(
        candidate, decision.decision_id, NOW,
    )

    assert result.record.status == ExecutionStatus.BLOCKED

    assert success_count(connection) == 0


def test_authorized_reminder_delivery(
    connection, coordinator, context,
    domain_id, variant,
):

    candidate = build_candidate(
        context,
        configuration_provider(domain_id),
        activity_id=f"{domain_id}-REM-001",
        source_id=f"{domain_id}-PERSONALIZER",
        created_at=NOW,
        authorization_id=f"{domain_id}-P001-AUTH-OUT",
    )

    decision = register_decision(
        connection, candidate, variant,
    )

    assert decision.outcome == OutboundDecision.APPROVE

    result = coordinator.deliver(
        candidate, decision.decision_id, NOW,
    )

    assert result.record.status == ExecutionStatus.DELIVERED

    assert success_count(connection) == 1


def test_state_version_change_requires_reevaluation(
    connection, coordinator, approved, monkeypatch,
):

    candidate, decision = approved

    original = DigitalTwinStateStore.get_current

    def changed_state(store, patient_id, domain_id):

        state = original(
            store, patient_id, domain_id,
        )

        return state.model_copy(
            update={
                "state_version": state.state_version + 1,
            }
        )

    monkeypatch.setattr(
        DigitalTwinStateStore,
        "get_current",
        changed_state,
    )

    result = coordinator.deliver(
        candidate, decision.decision_id, NOW,
    )

    assert result.record.status == (
        ExecutionStatus.REEVALUATION_REQUIRED
    )

    assert success_count(connection) == 0


def test_success_audit_failure_rolls_back_delivery(
    connection, coordinator, approved, monkeypatch,
):

    candidate, decision = approved

    original = AuditStore.record_execution_in_transaction

    def fail_success(store, execution):

        if execution.status == ExecutionStatus.DELIVERED:

            raise RuntimeError(
                "Injected delivery audit failure"
            )

        return original(store, execution)

    monkeypatch.setattr(
        AuditStore,
        "record_execution_in_transaction",
        fail_success,
    )

    result = coordinator.deliver(
        candidate, decision.decision_id, NOW,
    )

    assert result.record.status == (
        ExecutionStatus.DELIVERY_FAILED
    )

    assert result.persisted

    assert success_count(connection) == 0

    assert ExecutionStore(connection).count() == 1

    assert AuditStore(connection).count() == 1


def test_complete_audit_failure_never_returns_success(
    connection, coordinator, approved, monkeypatch,
):

    candidate, decision = approved

    def fail_all(*args):

        raise RuntimeError(
            "Injected complete audit failure"
        )

    monkeypatch.setattr(
        AuditStore,
        "record_execution_in_transaction",
        fail_all,
    )

    result = coordinator.deliver(
        candidate, decision.decision_id, NOW,
    )

    assert result.record.status == (
        ExecutionStatus.DELIVERY_FAILED
    )

    assert not result.persisted

    assert success_count(connection) == 0

    assert ExecutionStore(connection).count() == 0

    assert AuditStore(connection).count() == 0


def test_second_approval_cannot_deliver_twice(
    connection, coordinator, approved, variant,
):

    candidate, first_decision = approved

    first = coordinator.deliver(
        candidate, first_decision.decision_id, NOW,
    )

    assert first.record.status == ExecutionStatus.DELIVERED

    later = NOW + timedelta(seconds=1)

    service = GovernanceDecisionService(
        connection,
        policy_provider,
        configuration_provider,
    )

    registered = service.generate_and_register(
        candidate, variant, later,
    )

    decision = registered.decision

    assert decision is not None

    assert decision.decision_id != (
        first_decision.decision_id
    )

    second = coordinator.deliver(
        candidate, decision.decision_id, later,
    )

    assert second.record.status == ExecutionStatus.BLOCKED

    assert success_count(connection) == 1


def run_workflow(
    connection,
    domain_id,
    variant,
    **changes,
):

    from sa_dtag.interaction.outbound_workflow import (
        OutboundWorkflowService,
    )

    service = OutboundWorkflowService(
        connection,
        policy_provider,
        configuration_provider,
    )

    options = {
        "patient_id": f"{domain_id}-P001",
        "domain_id": domain_id,
        "source_id": f"{domain_id}-PERSONALIZER",
        "variant": variant,
        "evaluated_at": NOW,
    }

    options.update(changes)

    return service.run(**options)


def test_workflow_generated_candidate_delivered(
    connection, domain_id, variant,
):

    from sa_dtag.persistence.decision_store import (
        GovernanceDecisionStore,
    )

    before = DigitalTwinStateStore(
        connection
    ).get_current(
        f"{domain_id}-P001",
        domain_id,
    )

    result = run_workflow(
        connection,
        domain_id,
        variant,
    )

    assert result.candidate is not None

    assert result.decision.outcome == (
        OutboundDecision.APPROVE
    )

    assert result.execution.record.status == (
        ExecutionStatus.DELIVERED
    )

    assert result.execution.persisted

    assert RequestStore(
        connection
    ).candidates.get(
        result.candidate.candidate_id
    ) == result.candidate

    assert GovernanceDecisionStore(
        connection
    ).get(
        result.decision.decision_id
    ) == result.decision

    assert success_count(connection) == 1

    after = DigitalTwinStateStore(
        connection
    ).get_current(
        f"{domain_id}-P001",
        domain_id,
    )

    assert before == after


def test_workflow_identical_replay(
    connection, domain_id, variant,
):

    first = run_workflow(
        connection,
        domain_id,
        variant,
    )

    second = run_workflow(
        connection,
        domain_id,
        variant,
    )

    assert first.candidate == second.candidate

    assert first.decision == second.decision

    assert second.execution.replayed

    assert success_count(connection) == 1

    assert AuditStore(connection).count() == 1


def test_workflow_unregistered_source_blocked(
    connection, domain_id, variant,
):

    result = run_workflow(
        connection,
        domain_id,
        variant,
        source_id="UNREGISTERED-PERSONALIZER",
    )

    assert result.candidate is not None

    assert result.decision.outcome != (
        OutboundDecision.APPROVE
    )

    assert result.execution.record.status == (
        ExecutionStatus.BLOCKED
    )

    assert success_count(connection) == 0


def test_workflow_delayed_delivery_requires_reevaluation(
    connection, domain_id, variant,
):

    result = run_workflow(
        connection,
        domain_id,
        variant,
        delivered_at=NOW + timedelta(seconds=900),
    )

    assert result.decision.outcome == (
        OutboundDecision.APPROVE
    )

    assert result.execution.record.status == (
        ExecutionStatus.REEVALUATION_REQUIRED
    )

    assert success_count(connection) == 0


def test_workflow_disabled_participation(
    connection, domain_id, variant, monkeypatch,
):

    original = DigitalTwinStateStore.get_current

    def disabled_participation(
        store, patient_id, domain_id,
    ):

        state = original(
            store, patient_id, domain_id,
        )

        profile = state.profile.model_copy(
            update={"participation_enabled": False}
        )

        return state.model_copy(
            update={"profile": profile}
        )

    monkeypatch.setattr(
        DigitalTwinStateStore,
        "get_current",
        disabled_participation,
    )

    result = run_workflow(
        connection,
        domain_id,
        variant,
    )

    assert result.candidate is None
    assert result.decision is None
    assert result.execution is None

    assert ExecutionStore(connection).count() == 0

    assert AuditStore(connection).count() == 0


def test_workflow_missing_policy_prevents_delivery(
    connection, domain_id, variant,
):

    from sa_dtag.interaction.outbound_workflow import (
        OutboundWorkflowService,
    )

    def unavailable_provider(*args):

        raise RuntimeError(
            "Injected policy provider failure"
        )

    service = OutboundWorkflowService(
        connection,
        unavailable_provider,
        configuration_provider,
    )

    with pytest.raises(
        RuntimeError,
        match="Injected policy provider failure",
    ):

        service.run(
            patient_id=f"{domain_id}-P001",
            domain_id=domain_id,
            source_id=f"{domain_id}-PERSONALIZER",
            variant=variant,
            evaluated_at=NOW,
        )

    assert success_count(connection) == 0
