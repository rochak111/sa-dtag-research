from datetime import timedelta
from pathlib import Path

import pytest

from sa_dtag.governance.bindings import (
    build_request_binding_fields,
)

from sa_dtag.persistence.commit_store import (
    CommitIntegrityError,
    CommitLookupError,
    CommittedTransitionStore,
)

from sa_dtag.persistence.database import (
    database_connection,
    write_transaction,
)

from sa_dtag.persistence.decision_store import (
    GovernanceDecisionStore,
)

from sa_dtag.persistence.execution_store import (
    AuditStore,
    make_execution_repository,
)

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.records import RecordIntegrityError

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.persistence.state_store import (
    DigitalTwinStateStore,
)

from sa_dtag.schemas.commit import (
    CommittedTransitionRecord,
    IdempotencyStatus,
)

from sa_dtag.schemas.common import (
    Direction,
    InboundDecision,
    PolicyEffect,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    DecisionBinding,
    ExecutionRecord,
    ExecutionStatus,
    ExperimentalVariant,
    InboundDecisionRecord,
    LogicalPolicyID,
    PolicyEvaluationRecord,
)

from sa_dtag.schemas.requests import (
    contract_digest,
    feedback_content_digest,
)

from sa_dtag.schemas.state import (
    EngagementRecord,
    EngagementState,
    ParticipationKind,
)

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
        tmp_path / "committed.sqlite3"
    ) as connection:

        initialize_schema(connection)

        yield connection


@pytest.fixture
def store(connection):

    return CommittedTransitionStore(connection)


@pytest.fixture
def event(bundle):

    return bundle["feedback_events.json"][0]


@pytest.fixture
def transition(bundle):

    return bundle["state_transitions.json"][0]


@pytest.fixture
def committed(
    connection,
    bundle,
    event,
    transition,
):
    """
    Construct a synthetic historical commit for repository tests.

    Direct SQL and internal repositories are used only to create
    this controlled temporary test fixture.
    """

    initial_state = bundle["initial_states.json"][0]

    DigitalTwinStateStore(connection).initialize(
        initial_state
    )

    binding = DecisionBinding(
        **build_request_binding_fields(
            transition,
            event,
        ),
        variant=ExperimentalVariant.P1,
        policy_set_id="TEST-POLICY-SET",
        policy_set_version="v1",
        policy_set_sha256="a" * 64,
    )

    evaluation = PolicyEvaluationRecord(
        rule_id="TEST-PERMIT-RULE",
        policy_id=next(iter(LogicalPolicyID)),
        policy_version="v1",
        effect=PolicyEffect.PERMIT,
        applicability=TruthValue.TRUE,
        condition_result=TruthValue.TRUE,
        reason_code="TEST_AUTHORIZED",
    )

    decision = InboundDecisionRecord(
        decision_id="TEST-INBOUND-DECISION",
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

    participation = EngagementRecord(
        event_id=event.event_id,
        source_id=event.source_id,
        activity_id=event.payload.activity_id,
        participation_kind=ParticipationKind.COMPLETION,
        recorded_at=event.occurred_at,
    )

    after = initial_state.model_copy(
        update={
            "state_version": 2,
            "updated_at": SIMULATION_TIME,
            "last_transition_id": transition.transition_id,
            "engagement": EngagementState(
                completed_activities=1,
                engagement_points=20,
                participation_history=(participation,),
            ),
        }
    )

    execution = ExecutionRecord(
        execution_id="TEST-COMMITTED-EXECUTION",
        direction=Direction.INBOUND,
        request_id=transition.transition_id,
        request_sha256=contract_digest(transition),
        patient_id=transition.patient_id,
        domain_id=transition.domain_id,
        decision_id=decision.decision_id,
        status=ExecutionStatus.COMMITTED,
        executed_at=SIMULATION_TIME,
        reason_code="TEST_COMMITTED",
        state_version_before=1,
        state_version_after=2,
    )

    record = CommittedTransitionRecord(
        transition_id=transition.transition_id,
        source_id=event.source_id,
        event_id=event.event_id,
        patient_id=transition.patient_id,
        domain_id=transition.domain_id,
        decision_id=decision.decision_id,
        execution_id=execution.execution_id,
        state_version_before=1,
        state_version_after=2,
        transition_sha256=contract_digest(transition),
        event_content_sha256=feedback_content_digest(event),
        committed_at=SIMULATION_TIME,
    )

    requests = RequestStore(connection)

    with write_transaction(connection):

        requests.feedback.append_in_transaction(event)

        requests.transitions.append_in_transaction(
            transition
        )

        GovernanceDecisionStore(
            connection
        ).register_in_transaction(decision)

        connection.execute(
            """
            INSERT INTO digital_twin_states (
                patient_id,
                domain_id,
                state_version,
                state_sha256,
                state_json
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                after.patient_id,
                after.domain_id,
                after.state_version,
                contract_digest(after),
                after.model_dump_json(),
            ),
        )

        connection.execute(
            """
            UPDATE digital_twin_current
            SET state_version = ?
            WHERE patient_id = ?
              AND domain_id = ?
            """,
            (
                2,
                after.patient_id,
                after.domain_id,
            ),
        )

        make_execution_repository(
            connection
        ).append_in_transaction(execution)

        AuditStore(
            connection
        ).record_execution_in_transaction(execution)

        connection.execute(
            """
            INSERT INTO committed_transitions (
                transition_id,
                source_id,
                event_id,
                patient_id,
                domain_id,
                decision_id,
                execution_id,
                state_version_before,
                state_version_after,
                event_content_sha256,
                transition_sha256,
                committed_at
            )
            VALUES (
                :transition_id,
                :source_id,
                :event_id,
                :patient_id,
                :domain_id,
                :decision_id,
                :execution_id,
                :state_version_before,
                :state_version_after,
                :event_content_sha256,
                :transition_sha256,
                :committed_at
            )
            """,
            record.model_dump(mode="json"),
        )

    return record


def test_missing_commit_lookup(store):

    assert store.get_by_transition(
        "UNKNOWN-TRANSITION"
    ) is None

    assert store.get_by_event(
        "UNKNOWN-SOURCE",
        "UNKNOWN-EVENT",
    ) is None


def test_new_request_classification(
    store,
    transition,
    event,
):

    result = store.resolve(
        transition,
        event,
    )

    assert result.status == IdempotencyStatus.NEW

    assert result.committed_transition is None


def test_committed_transition_lookup(
    store,
    committed,
):

    assert store.get_by_transition(
        committed.transition_id
    ) == committed

    assert store.get_by_event(
        committed.source_id,
        committed.event_id,
    ) == committed

    assert store.count() == 1


def test_exact_replay(
    store,
    committed,
    transition,
    event,
):

    result = store.resolve(
        transition,
        event,
    )

    assert result.status == (
        IdempotencyStatus.EXACT_REPLAY
    )

    assert result.committed_transition == committed


def test_replay_with_different_receipt_timestamp(
    store,
    committed,
    transition,
    event,
):

    replay = event.model_copy(
        update={
            "received_at": (
                event.received_at
                + timedelta(seconds=10)
            ),
        }
    )

    assert store.resolve(
        transition,
        replay,
    ).status == IdempotencyStatus.EXACT_REPLAY


def test_same_transition_identity_changed_content(
    store,
    committed,
    transition,
    event,
):

    conflict = transition.model_copy(
        update={
            "expected_state_version": 2,
        }
    )

    assert store.resolve(
        conflict,
        event,
    ).status == IdempotencyStatus.TRANSITION_CONFLICT


def test_same_event_identity_changed_content(
    store,
    committed,
    transition,
    event,
):

    conflict = event.model_copy(
        update={
            "occurred_at": (
                event.occurred_at
                - timedelta(seconds=1)
            ),
        }
    )

    assert store.resolve(
        transition,
        conflict,
    ).status == IdempotencyStatus.EVENT_CONTENT_CONFLICT


def test_same_event_new_transition_identity(
    store,
    committed,
    transition,
    event,
):

    duplicate = transition.model_copy(
        update={
            "transition_id": "DIFFERENT-TRANSITION",
        }
    )

    assert store.resolve(
        duplicate,
        event,
    ).status == IdempotencyStatus.EVENT_ALREADY_COMMITTED


def test_new_transition_with_conflicting_event_content(
    store,
    committed,
    transition,
    event,
):

    duplicate = transition.model_copy(
        update={
            "transition_id": "DIFFERENT-TRANSITION",
        }
    )

    conflict = event.model_copy(
        update={
            "occurred_at": (
                event.occurred_at
                - timedelta(seconds=1)
            ),
        }
    )

    assert store.resolve(
        duplicate,
        conflict,
    ).status == IdempotencyStatus.EVENT_CONTENT_CONFLICT


def test_same_event_id_from_different_source(
    store,
    committed,
    transition,
    event,
):

    other_event = event.model_copy(
        update={
            "source_id": "DIFFERENT-SOURCE",
        }
    )

    other_transition = transition.model_copy(
        update={
            "transition_id": "DIFFERENT-TRANSITION",
            "source_id": "DIFFERENT-SOURCE",
        }
    )

    assert store.resolve(
        other_transition,
        other_event,
    ).status == IdempotencyStatus.NEW


def test_mismatched_transition_event_identity(
    store,
    transition,
    event,
):

    modified = event.model_copy(
        update={
            "event_id": "DIFFERENT-EVENT",
        }
    )

    with pytest.raises(
        CommitLookupError,
        match="identity mismatch",
    ):

        store.resolve(
            transition,
            modified,
        )


def test_committed_transition_digest_tampering(
    connection,
    store,
    committed,
):

    connection.execute(
        """
        UPDATE committed_transitions
        SET transition_sha256 = ?
        WHERE transition_id = ?
        """,
        (
            "0" * 64,
            committed.transition_id,
        ),
    )

    with pytest.raises(
        CommitIntegrityError,
        match="transition digest mismatch",
    ):

        store.get_by_transition(
            committed.transition_id
        )


def test_committed_event_digest_tampering(
    connection,
    store,
    committed,
):

    connection.execute(
        """
        UPDATE committed_transitions
        SET event_content_sha256 = ?
        WHERE transition_id = ?
        """,
        (
            "0" * 64,
            committed.transition_id,
        ),
    )

    with pytest.raises(
        CommitIntegrityError,
        match="event digest mismatch",
    ):

        store.get_by_transition(
            committed.transition_id
        )


def test_committed_execution_missing_audit(
    connection,
    store,
    committed,
):

    connection.execute(
        """
        DELETE FROM audit_records
        WHERE execution_id = ?
        """,
        (committed.execution_id,),
    )

    with pytest.raises(RecordIntegrityError):

        store.get_by_transition(
            committed.transition_id
        )


def test_committed_state_snapshot_binding_mismatch(
    connection,
    store,
    committed,
):

    state = DigitalTwinStateStore(
        connection
    ).get_current(
        committed.patient_id,
        committed.domain_id,
    )

    modified = state.model_copy(
        update={
            "last_transition_id": "DIFFERENT-TRANSITION",
        }
    )

    connection.execute(
        """
        UPDATE digital_twin_states
        SET state_json = ?,
            state_sha256 = ?
        WHERE patient_id = ?
          AND domain_id = ?
          AND state_version = ?
        """,
        (
            modified.model_dump_json(),
            contract_digest(modified),
            modified.patient_id,
            modified.domain_id,
            modified.state_version,
        ),
    )

    with pytest.raises(
        CommitIntegrityError,
        match="state snapshot binding mismatch",
    ):

        store.get_by_transition(
            committed.transition_id
        )


def test_commit_timestamp_mismatch(
    connection,
    store,
    committed,
):

    altered = (
        committed.committed_at
        + timedelta(seconds=1)
    )

    connection.execute(
        """
        UPDATE committed_transitions
        SET committed_at = ?
        WHERE transition_id = ?
        """,
        (
            altered.isoformat(),
            committed.transition_id,
        ),
    )

    with pytest.raises(
        CommitIntegrityError,
        match="execution binding mismatch",
    ):

        store.get_by_transition(
            committed.transition_id
        )
