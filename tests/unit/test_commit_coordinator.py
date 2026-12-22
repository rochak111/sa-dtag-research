from datetime import timedelta
from pathlib import Path

import pytest

from pydantic import ValidationError

from sa_dtag.governance.bindings import (
    build_request_binding_fields,
)

from sa_dtag.persistence.commit_coordinator import (
    CommitConflictError,
    CommitCoordinator,
    CommitPreconditionError,
    CommitRevalidationError,
)

from sa_dtag.persistence.commit_store import (
    CommittedTransitionStore,
)

from sa_dtag.persistence.database import database_connection

from sa_dtag.persistence.decision_store import (
    GovernanceDecisionStore,
)

from sa_dtag.persistence.execution_store import (
    AuditStore,
    ExecutionStore,
)

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.registry_seed import (
    seed_registry_fixtures,
)

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.persistence.state_seed import seed_initial_states

from sa_dtag.persistence.state_store import (
    DigitalTwinStateStore,
    StateVersionConflictError,
)

from sa_dtag.schemas.authority import SourceStatus

from sa_dtag.schemas.common import (
    Direction,
    InboundDecision,
    PolicyEffect,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    DecisionBinding,
    ExecutionStatus,
    ExperimentalVariant,
    InboundDecisionRecord,
    LogicalPolicyID,
    NonAuthorizingOutcome,
    PolicyDirection,
    PolicyEvaluationRecord,
    PolicyRule,
    PolicySet,
    RegistryBinding,
    RegistryKind,
)

from sa_dtag.schemas.requests import contract_digest

from sa_dtag.simulation.configuration import (
    load_domain_configuration,
)

from sa_dtag.simulation.fixtures import (
    SIMULATION_TIME,
    generate_fixture_bundle,
)


ROOT = Path(__file__).resolve().parents[2]

DATASET = ROOT / "datasets/synthetic/generated/v1"


@pytest.fixture(scope="module")
def bundle():

    return generate_fixture_bundle(ROOT)


@pytest.fixture
def connection(tmp_path):

    with database_connection(
        tmp_path / "coordinator.sqlite3"
    ) as connection:

        initialize_schema(connection)

        seed_registry_fixtures(
            connection,
            ROOT,
            DATASET,
        )

        seed_initial_states(
            connection,
            ROOT,
            DATASET,
        )

        yield connection


@pytest.fixture
def policy():

    # Select a valid inbound policy identity for the
    # illustrative test rule.

    rule = None

    for policy_id in LogicalPolicyID:

        try:

            rule = PolicyRule(
                rule_id="TEST-PERMIT-RULE",
                policy_id=policy_id,
                policy_version="v1",
                direction=PolicyDirection.INBOUND,
                applicability_key="TEST_APPLICABLE",
                condition_key="TEST_PERMIT",
                effect=PolicyEffect.PERMIT,
                reason_code="TEST_PERMIT",
            )

            break

        except ValidationError:

            continue

    assert rule is not None

    return PolicySet(
        policy_set_id="TEST-POLICY-SET",
        policy_set_version="v1",
        variant=ExperimentalVariant.P1,
        rules=(rule,),
    )


def configuration(domain_id):

    return load_domain_configuration(
        ROOT / f"configs/domains/{domain_id.lower()}.yaml",
        ROOT / "configs/domains/shared_feedback_v1.yaml",
    )


def controlled_revalidator(context):
    """
    Controlled test substitute, not an implemented policy engine.
    """

    return context.decision.model_copy(
        update={
            "evaluated_at": context.applied_at,
            "valid_until": (
                context.applied_at
                + timedelta(minutes=15)
            ),
        }
    )


def make_coordinator(
    connection,
    policy,
    revalidator=controlled_revalidator,
):

    return CommitCoordinator(
        connection=connection,
        policy_provider=lambda variant, domain_id: policy,
        configuration_provider=configuration,
        revalidator=revalidator,
    )


def registry_reference(kind, identifier, record):

    return RegistryBinding(
        registry=kind,
        record_id=getattr(record, identifier),
        record_version=record.record_version,
        record_sha256=contract_digest(record),
    )


def prepare(
    connection,
    bundle,
    policy,
    kind="ACTIVITY_COMPLETION",
    include_source=True,
):

    event = next(
        record
        for record in bundle["feedback_events.json"]
        if record.domain_id == "UC01"
        and str(record.kind) == kind
    )

    transition = next(
        record
        for record in bundle["state_transitions.json"]
        if record.event_id == event.event_id
    )

    requests = RequestStore(connection)

    requests.feedback.append(event)

    requests.transitions.append(transition)

    registries = RegistryStore(connection)

    references = []

    if include_source:

        source = registries.sources.get_latest(
            event.source_id
        )

        references.append(
            registry_reference(
                RegistryKind.SOURCE,
                "source_id",
                source,
            )
        )

    if kind == "OBSERVATION_REPORTED":

        authorization = (
            registries.authorizations.get_latest(
                event.claims.authorization_id
            )
        )

        issuer = registries.sources.get_latest(
            authorization.issuer_source_id
        )

        evidence = registries.evidence.get_latest(
            event.claims.evidence_id
        )

        verification = (
            registries.verification.get_latest(
                event.claims.verification_id
            )
        )

        references.extend([
            registry_reference(
                RegistryKind.AUTHORIZATION,
                "authorization_id",
                authorization,
            ),
            registry_reference(
                RegistryKind.SOURCE,
                "source_id",
                issuer,
            ),
            registry_reference(
                RegistryKind.EVIDENCE,
                "evidence_id",
                evidence,
            ),
            registry_reference(
                RegistryKind.VERIFICATION,
                "verification_id",
                verification,
            ),
        ])

    binding = DecisionBinding(
        **build_request_binding_fields(
            transition,
            event,
        ),
        variant=policy.variant,
        policy_set_id=policy.policy_set_id,
        policy_set_version=policy.policy_set_version,
        policy_set_sha256=contract_digest(policy),
        registry_bindings=tuple(references),
    )

    evaluation = PolicyEvaluationRecord(
        rule_id=policy.rules[0].rule_id,
        policy_id=policy.rules[0].policy_id,
        policy_version=policy.rules[0].policy_version,
        effect=PolicyEffect.PERMIT,
        applicability=TruthValue.TRUE,
        condition_result=TruthValue.TRUE,
        reason_code="TEST_AUTHORIZED",
    )

    decision = InboundDecisionRecord(
        decision_id=(
            f"TEST-DECISION-{transition.transition_id}"
        ),
        direction=Direction.INBOUND,
        outcome=InboundDecision.AUTHORIZE_UPDATE,
        binding=binding,
        evaluated_at=SIMULATION_TIME,
        valid_until=(
            SIMULATION_TIME
            + timedelta(minutes=15)
        ),
        reason_codes=("TEST_AUTHORIZED",),
        policy_evaluations=(evaluation,),
    )

    GovernanceDecisionStore(connection).register(
        decision
    )

    return transition, event, decision


def commit_prepared(coordinator, prepared):

    transition, event, decision = prepared

    return coordinator.commit(
        transition,
        event,
        decision.decision_id,
        SIMULATION_TIME,
    )


def test_atomic_completion_commit(
    connection,
    bundle,
    policy,
):

    prepared = prepare(
        connection,
        bundle,
        policy,
    )

    result = commit_prepared(
        make_coordinator(connection, policy),
        prepared,
    )

    assert result.persisted is True

    assert result.replayed is False

    assert result.record.status == (
        ExecutionStatus.COMMITTED
    )

    state = DigitalTwinStateStore(
        connection
    ).get_current(
        "UC01-P001",
        "UC01",
    )

    assert state.state_version == 2

    assert state.engagement.engagement_points == 20

    assert state.engagement.completed_activities == 1

    assert ExecutionStore(connection).count() == 1

    assert AuditStore(connection).count() == 1

    assert CommittedTransitionStore(
        connection
    ).count() == 1


def test_atomic_observation_commit(
    connection,
    bundle,
    policy,
):

    prepared = prepare(
        connection,
        bundle,
        policy,
        kind="OBSERVATION_REPORTED",
    )

    result = commit_prepared(
        make_coordinator(connection, policy),
        prepared,
    )

    assert result.record.status == (
        ExecutionStatus.COMMITTED
    )

    state = DigitalTwinStateStore(
        connection
    ).get_current(
        "UC01-P001",
        "UC01",
    )

    assert state.state_version == 2

    assert len(state.clinical_relevant.observations) == 1

    assert state.engagement.engagement_points == 0


def test_exact_replay_returns_original_execution(
    connection,
    bundle,
    policy,
):

    prepared = prepare(
        connection,
        bundle,
        policy,
    )

    coordinator = make_coordinator(
        connection,
        policy,
    )

    first = commit_prepared(
        coordinator,
        prepared,
    )

    transition, event, decision = prepared

    retry = event.model_copy(
        update={
            "received_at": (
                event.received_at
                + timedelta(seconds=10)
            ),
        }
    )

    replay = coordinator.commit(
        transition,
        retry,
        decision.decision_id,
        SIMULATION_TIME + timedelta(seconds=10),
    )

    assert replay.replayed is True

    assert replay.record == first.record

    assert ExecutionStore(connection).count() == 1

    assert AuditStore(connection).count() == 1

    state = DigitalTwinStateStore(
        connection
    ).get_current(
        "UC01-P001",
        "UC01",
    )

    assert state.state_version == 2

    assert state.engagement.engagement_points == 20


def test_replay_with_wrong_decision_identity(
    connection,
    bundle,
    policy,
):

    prepared = prepare(
        connection,
        bundle,
        policy,
    )

    coordinator = make_coordinator(
        connection,
        policy,
    )

    commit_prepared(coordinator, prepared)

    transition, event, _ = prepared

    with pytest.raises(
        CommitConflictError,
        match="Replay decision identity mismatch",
    ):

        coordinator.commit(
            transition,
            event,
            "DIFFERENT-DECISION",
            SIMULATION_TIME,
        )


def test_duplicate_event_new_transition(
    connection,
    bundle,
    policy,
):

    prepared = prepare(
        connection,
        bundle,
        policy,
    )

    coordinator = make_coordinator(
        connection,
        policy,
    )

    commit_prepared(coordinator, prepared)

    transition, event, decision = prepared

    duplicate = transition.model_copy(
        update={
            "transition_id": "OTHER-TRANSITION",
        }
    )

    with pytest.raises(
        CommitConflictError,
        match="EVENT_ALREADY_COMMITTED",
    ):

        coordinator.commit(
            duplicate,
            event,
            decision.decision_id,
            SIMULATION_TIME,
        )


def test_changed_event_after_commit(
    connection,
    bundle,
    policy,
):

    prepared = prepare(
        connection,
        bundle,
        policy,
    )

    coordinator = make_coordinator(
        connection,
        policy,
    )

    commit_prepared(coordinator, prepared)

    transition, event, decision = prepared

    altered = event.model_copy(
        update={
            "occurred_at": (
                event.occurred_at
                - timedelta(seconds=1)
            ),
        }
    )

    with pytest.raises(
        CommitConflictError,
        match="EVENT_CONTENT_CONFLICT",
    ):

        coordinator.commit(
            transition,
            altered,
            decision.decision_id,
            SIMULATION_TIME,
        )


def test_stale_second_transition_rejected(
    connection,
    bundle,
    policy,
):

    completion = prepare(
        connection,
        bundle,
        policy,
    )

    observation = prepare(
        connection,
        bundle,
        policy,
        kind="OBSERVATION_REPORTED",
    )

    coordinator = make_coordinator(
        connection,
        policy,
    )

    commit_prepared(
        coordinator,
        completion,
    )

    with pytest.raises(StateVersionConflictError):

        commit_prepared(
            coordinator,
            observation,
        )

    assert CommittedTransitionStore(
        connection
    ).count() == 1


def test_expired_registered_decision(
    connection,
    bundle,
    policy,
):

    transition, event, decision = prepare(
        connection,
        bundle,
        policy,
    )

    coordinator = make_coordinator(
        connection,
        policy,
    )

    with pytest.raises(
        CommitPreconditionError,
        match="validity period",
    ):

        coordinator.commit(
            transition,
            event,
            decision.decision_id,
            decision.valid_until,
        )


def test_changed_active_policy(
    connection,
    bundle,
    policy,
):

    prepared = prepare(
        connection,
        bundle,
        policy,
    )

    changed = policy.model_copy(
        update={
            "policy_set_version": "v2",
        }
    )

    with pytest.raises(
        CommitPreconditionError,
        match="Active policy set differs",
    ):

        commit_prepared(
            make_coordinator(connection, changed),
            prepared,
        )


def test_changed_source_registry(
    connection,
    bundle,
    policy,
):

    prepared = prepare(
        connection,
        bundle,
        policy,
    )

    _, event, _ = prepared

    sources = RegistryStore(connection).sources

    original = sources.get_latest(
        event.source_id
    )

    sources.append(
        original.model_copy(
            update={
                "record_version": 2,
                "status": SourceStatus.INACTIVE,
            }
        )
    )

    with pytest.raises(
        CommitPreconditionError,
        match="registry binding changed",
    ):

        commit_prepared(
            make_coordinator(connection, policy),
            prepared,
        )


def test_revalidation_denies_commit(
    connection,
    bundle,
    policy,
):

    prepared = prepare(
        connection,
        bundle,
        policy,
    )

    def deny(context):

        evaluation = PolicyEvaluationRecord(
            rule_id=policy.rules[0].rule_id,
            policy_id=policy.rules[0].policy_id,
            policy_version=policy.rules[0].policy_version,
            effect=PolicyEffect.REQUIRE,
            applicability=TruthValue.TRUE,
            condition_result=TruthValue.FALSE,
            blocking_outcome=NonAuthorizingOutcome.REJECT,
            reason_code="TEST_DENIED",
        )

        return context.decision.model_copy(
            update={
                "outcome": InboundDecision.REJECT,
                "valid_until": None,
                "policy_evaluations": (evaluation,),
                "reason_codes": ("TEST_DENIED",),
            }
        )

    with pytest.raises(
        CommitRevalidationError,
        match="denied commit",
    ):

        commit_prepared(
            make_coordinator(
                connection,
                policy,
                revalidator=deny,
            ),
            prepared,
        )

    assert ExecutionStore(connection).count() == 0


def test_revalidation_binding_mismatch(
    connection,
    bundle,
    policy,
):

    prepared = prepare(
        connection,
        bundle,
        policy,
    )

    def changed(context):

        fresh = controlled_revalidator(context)

        return fresh.model_copy(
            update={
                "binding": fresh.binding.model_copy(
                    update={
                        "policy_set_sha256": "0" * 64,
                    }
                ),
            }
        )

    with pytest.raises(
        CommitRevalidationError,
        match="binding differs",
    ):

        commit_prepared(
            make_coordinator(
                connection,
                policy,
                revalidator=changed,
            ),
            prepared,
        )


def test_unregistered_request_rejected(
    connection,
    bundle,
    policy,
):

    event = bundle["feedback_events.json"][0]

    transition = bundle["state_transitions.json"][0]

    with pytest.raises(
        CommitPreconditionError,
        match="Persisted request",
    ):

        make_coordinator(
            connection,
            policy,
        ).commit(
            transition,
            event,
            "UNKNOWN-DECISION",
            SIMULATION_TIME,
        )


def test_unregistered_decision_rejected(
    connection,
    bundle,
    policy,
):

    transition, event, _ = prepare(
        connection,
        bundle,
        policy,
    )

    with pytest.raises(
        CommitPreconditionError,
        match="authorizing inbound decision",
    ):

        make_coordinator(
            connection,
            policy,
        ).commit(
            transition,
            event,
            "UNKNOWN-DECISION",
            SIMULATION_TIME,
        )


def test_audit_failure_rolls_back_every_write(
    connection,
    bundle,
    policy,
    monkeypatch,
):

    prepared = prepare(
        connection,
        bundle,
        policy,
    )

    def fail(*args, **kwargs):

        raise RuntimeError(
            "simulated audit persistence failure"
        )

    monkeypatch.setattr(
        AuditStore,
        "record_execution_in_transaction",
        fail,
    )

    with pytest.raises(
        RuntimeError,
        match="simulated audit persistence failure",
    ):

        commit_prepared(
            make_coordinator(connection, policy),
            prepared,
        )

    states = DigitalTwinStateStore(connection)

    state = states.get_current(
        "UC01-P001",
        "UC01",
    )

    assert state.state_version == 1

    assert state.engagement.engagement_points == 0

    assert states.count_state_versions() == 8

    assert ExecutionStore(connection).count() == 0

    assert AuditStore(connection).count() == 0

    assert CommittedTransitionStore(
        connection
    ).count() == 0

    assert not connection.in_transaction


def test_revalidation_provider_mandatory(
    connection,
    policy,
):

    with pytest.raises(TypeError):

        make_coordinator(
            connection,
            policy,
            revalidator=None,
        )


def test_missing_source_binding_rejected(
    connection,
    bundle,
    policy,
):

    prepared = prepare(
        connection,
        bundle,
        policy,
        include_source=False,
    )

    with pytest.raises(
        CommitPreconditionError,
        match="source binding missing",
    ):

        commit_prepared(
            make_coordinator(connection, policy),
            prepared,
        )
