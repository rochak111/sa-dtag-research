from datetime import timedelta
from pathlib import Path

import pytest

from sa_dtag.governance.bindings import (
    build_request_binding_fields,
)

from sa_dtag.persistence.database import (
    TransactionError,
    database_connection,
    write_transaction,
)

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.decision_store import (
    DecisionBindingError,
    GovernanceDecisionStore,
)

from sa_dtag.persistence.records import (
    RecordConflictError,
    RecordIntegrityError,
)

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.schemas.authority import SourceStatus

from sa_dtag.schemas.common import (
    Direction,
    InboundDecision,
    OutboundDecision,
    PolicyEffect,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    DecisionBinding,
    ExperimentalVariant,
    InboundDecisionRecord,
    LogicalPolicyID,
    NonAuthorizingOutcome,
    OutboundDecisionRecord,
    PolicyEvaluationRecord,
    RegistryBinding,
    RegistryKind,
)

from sa_dtag.schemas.requests import contract_digest

from sa_dtag.simulation.fixtures import (
    SIMULATION_TIME,
    generate_fixture_bundle,
)


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def bundle():
    return generate_fixture_bundle(ROOT)


@pytest.fixture
def connection(tmp_path):

    with database_connection(
        tmp_path / "decisions.sqlite3"
    ) as connection:

        initialize_schema(connection)

        yield connection


@pytest.fixture
def requests(connection):
    return RequestStore(connection)


@pytest.fixture
def store(connection):
    return GovernanceDecisionStore(connection)


@pytest.fixture
def candidate(bundle):
    return bundle["recommendations.json"][0]


@pytest.fixture
def event(bundle):
    return bundle["feedback_events.json"][0]


@pytest.fixture
def transition(bundle):
    return bundle["state_transitions.json"][0]


def make_decision(
    request,
    event=None,
    registry_bindings=(),
):

    fields = build_request_binding_fields(
        request,
        event,
    )

    binding = DecisionBinding(
        **fields,
        variant=ExperimentalVariant.P1,
        policy_set_id="TEST-POLICY-SET",
        policy_set_version="v1",
        policy_set_sha256="a" * 64,
        registry_bindings=registry_bindings,
    )

    evaluation = PolicyEvaluationRecord(
        rule_id="TEST-RULE",
        policy_id=next(iter(LogicalPolicyID)),
        policy_version="v1",
        effect=PolicyEffect.REQUIRE,
        applicability=TruthValue.TRUE,
        condition_result=TruthValue.FALSE,
        blocking_outcome=NonAuthorizingOutcome.REJECT,
        reason_code="TEST_REJECTION",
    )

    common = {
        "decision_id": (
            f"TEST-DECISION-{fields['request_id']}"
        ),
        "binding": binding,
        "evaluated_at": SIMULATION_TIME,
        "reason_codes": ("TEST_REJECTION",),
        "policy_evaluations": (evaluation,),
    }

    if fields["direction"] == Direction.OUTBOUND:

        return OutboundDecisionRecord(
            direction=Direction.OUTBOUND,
            outcome=OutboundDecision.REJECT,
            **common,
        )

    return InboundDecisionRecord(
        direction=Direction.INBOUND,
        outcome=InboundDecision.REJECT,
        **common,
    )


def modify_binding(decision, **updates):

    return decision.model_copy(
        update={
            "binding": decision.binding.model_copy(
                update=updates
            ),
        }
    )


def test_outbound_decision_round_trip(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    decision = make_decision(candidate)

    assert store.register(decision) is True

    assert store.get(
        decision.decision_id
    ) == decision


def test_inbound_decision_round_trip(
    store,
    requests,
    event,
    transition,
):

    requests.feedback.append(event)

    requests.transitions.append(transition)

    decision = make_decision(
        transition,
        event,
    )

    assert store.register(decision) is True

    assert store.get(
        decision.decision_id
    ) == decision


def test_identical_decision_replay(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    decision = make_decision(candidate)

    assert store.register(decision) is True
    assert store.register(decision) is False

    assert store.count() == 1


def test_conflicting_decision_identity(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    decision = make_decision(candidate)

    store.register(decision)

    conflict = decision.model_copy(
        update={
            "evaluated_at": (
                decision.evaluated_at
                + timedelta(seconds=1)
            )
        }
    )

    with pytest.raises(RecordConflictError):

        store.register(conflict)


def test_unknown_candidate_rejected(
    store,
    candidate,
):

    decision = make_decision(candidate)

    with pytest.raises(
        DecisionBindingError,
        match="candidate not found",
    ):

        store.register(decision)


def test_unknown_transition_rejected(
    store,
    event,
    transition,
):

    decision = make_decision(
        transition,
        event,
    )

    with pytest.raises(
        DecisionBindingError,
        match="transition not found",
    ):

        store.register(decision)


def test_missing_feedback_event_rejected(
    store,
    requests,
    event,
    transition,
):

    requests.transitions.append(transition)

    decision = make_decision(
        transition,
        event,
    )

    with pytest.raises(
        DecisionBindingError,
        match="feedback event not found",
    ):

        store.register(decision)


def test_request_digest_mismatch(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    decision = modify_binding(
        make_decision(candidate),
        request_sha256="0" * 64,
    )

    with pytest.raises(
        DecisionBindingError,
        match="request_sha256",
    ):

        store.register(decision)


def test_source_binding_mismatch(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    decision = modify_binding(
        make_decision(candidate),
        source_id="WRONG-SOURCE",
    )

    with pytest.raises(
        DecisionBindingError,
        match="source_id",
    ):

        store.register(decision)


def test_state_version_binding_mismatch(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    decision = modify_binding(
        make_decision(candidate),
        expected_state_version=2,
    )

    with pytest.raises(
        DecisionBindingError,
        match="expected_state_version",
    ):

        store.register(decision)


def test_outbound_operation_digest_mismatch(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    decision = make_decision(candidate)

    operation = decision.binding.operations[0].model_copy(
        update={
            "value_sha256": "0" * 64,
        }
    )

    altered = modify_binding(
        decision,
        operations=(operation,),
    )

    with pytest.raises(
        DecisionBindingError,
        match="operations",
    ):

        store.register(altered)


def test_inbound_event_digest_mismatch(
    store,
    requests,
    event,
    transition,
):

    requests.feedback.append(event)

    requests.transitions.append(transition)

    decision = modify_binding(
        make_decision(transition, event),
        event_content_sha256="0" * 64,
    )

    with pytest.raises(
        DecisionBindingError,
        match="event_content_sha256",
    ):

        store.register(decision)


def test_inbound_operation_digest_mismatch(
    store,
    requests,
    event,
    transition,
):

    requests.feedback.append(event)

    requests.transitions.append(transition)

    decision = make_decision(
        transition,
        event,
    )

    operations = list(
        decision.binding.operations
    )

    operations[0] = operations[0].model_copy(
        update={
            "value_sha256": "0" * 64,
        }
    )

    altered = modify_binding(
        decision,
        operations=tuple(operations),
    )

    with pytest.raises(
        DecisionBindingError,
        match="operations",
    ):

        store.register(altered)


def source_binding(source):

    return RegistryBinding(
        registry=RegistryKind.SOURCE,
        record_id=source.source_id,
        record_version=source.record_version,
        record_sha256=contract_digest(source),
    )


def test_unknown_registry_version_rejected(
    store,
    requests,
    candidate,
    bundle,
):

    requests.candidates.append(candidate)

    source = bundle["sources.json"][0]

    decision = make_decision(
        candidate,
        registry_bindings=(
            source_binding(source),
        ),
    )

    with pytest.raises(
        DecisionBindingError,
        match="registry version not found",
    ):

        store.register(decision)


def test_registry_digest_mismatch(
    connection,
    store,
    requests,
    candidate,
    bundle,
):

    requests.candidates.append(candidate)

    source = bundle["sources.json"][0]

    RegistryStore(connection).sources.append(
        source
    )

    reference = source_binding(source).model_copy(
        update={
            "record_sha256": "0" * 64,
        }
    )

    decision = make_decision(
        candidate,
        registry_bindings=(reference,),
    )

    with pytest.raises(
        DecisionBindingError,
        match="Registry binding digest mismatch",
    ):

        store.register(decision)


def test_historical_registry_binding_preserved(
    connection,
    store,
    requests,
    candidate,
    bundle,
):

    requests.candidates.append(candidate)

    registry = RegistryStore(connection)

    source = bundle["sources.json"][0]

    registry.sources.append(source)

    decision = make_decision(
        candidate,
        registry_bindings=(
            source_binding(source),
        ),
    )

    store.register(decision)

    changed = source.model_copy(
        update={
            "record_version": 2,
            "status": SourceStatus.INACTIVE,
        }
    )

    registry.sources.append(changed)

    assert store.get(
        decision.decision_id
    ) == decision

    assert registry.sources.get_latest(
        source.source_id
    ).record_version == 2


def test_persisted_decision_digest_mismatch(
    connection,
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    decision = make_decision(candidate)

    store.register(decision)

    connection.execute(
        """
        UPDATE governance_decisions
        SET record_sha256 = ?
        WHERE decision_id = ?
        """,
        (
            "0" * 64,
            decision.decision_id,
        ),
    )

    with pytest.raises(
        RecordIntegrityError,
        match="digest mismatch",
    ):

        store.get(decision.decision_id)


def test_request_and_decision_atomic_rollback(
    connection,
    store,
    requests,
    candidate,
):

    decision = make_decision(candidate)

    with pytest.raises(
        RuntimeError,
        match="simulated failure",
    ):

        with write_transaction(connection):

            requests.candidates.append_in_transaction(
                candidate
            )

            store.register_in_transaction(decision)

            raise RuntimeError("simulated failure")

    assert requests.candidates.count() == 0

    assert store.count() == 0


def test_decision_registration_does_not_execute(
    connection,
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    store.register(
        make_decision(candidate)
    )

    for table in (
        "execution_records",
        "committed_transitions",
        "digital_twin_states",
    ):

        count = connection.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]

        assert count == 0


def test_missing_decision_returns_none(store):

    assert store.get(
        "UNKNOWN-DECISION"
    ) is None


def test_internal_registration_requires_transaction(
    store,
    candidate,
):

    with pytest.raises(
        TransactionError,
        match="active transaction",
    ):

        store.register_in_transaction(
            make_decision(candidate)
        )
