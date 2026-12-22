from datetime import timedelta
from pathlib import Path

import pytest

from pydantic import ValidationError

from sa_dtag.persistence.database import (
    TransactionError,
    database_connection,
    write_transaction,
)

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.records import (
    RecordConflictError,
    RecordIntegrityError,
)

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.simulation.fixtures import (
    generate_fixture_bundle,
)


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def bundle():
    return generate_fixture_bundle(ROOT)


@pytest.fixture
def connection(tmp_path):

    with database_connection(
        tmp_path / "requests.sqlite3"
    ) as connection:

        initialize_schema(connection)

        yield connection


@pytest.fixture
def store(connection):
    return RequestStore(connection)


@pytest.fixture
def candidate(bundle):
    return bundle["recommendations.json"][0]


@pytest.fixture
def event(bundle):
    return bundle["feedback_events.json"][0]


@pytest.fixture
def transition(bundle):
    return bundle["state_transitions.json"][0]


def test_candidate_round_trip(store, candidate):

    assert store.candidates.append(candidate) is True

    assert store.candidates.get(
        candidate.candidate_id
    ) == candidate


def test_candidate_replay(store, candidate):

    assert store.candidates.append(candidate) is True
    assert store.candidates.append(candidate) is False

    assert store.candidates.count() == 1


def test_candidate_identity_conflict(store, candidate):

    store.candidates.append(candidate)

    activity = candidate.activity.model_copy(
        update={
            "message": "Different synthetic message",
        }
    )

    conflict = candidate.model_copy(
        update={"activity": activity}
    )

    with pytest.raises(RecordConflictError):
        store.candidates.append(conflict)

    assert store.candidates.count() == 1


def test_feedback_round_trip(store, event):

    assert store.feedback.append(event) is True

    assert store.feedback.get(
        event.source_id,
        event.event_id,
    ) == event


def test_feedback_replay_preserves_first_receipt(
    store,
    event,
):

    store.feedback.append(event)

    replay = event.model_copy(
        update={
            "received_at": (
                event.received_at
                + timedelta(seconds=10)
            ),
        }
    )

    assert store.feedback.append(replay) is False

    stored = store.feedback.get(
        event.source_id,
        event.event_id,
    )

    assert stored.received_at == event.received_at

    assert store.feedback.count() == 1


def test_feedback_content_conflict(store, event):

    store.feedback.append(event)

    conflict = event.model_copy(
        update={
            "occurred_at": (
                event.occurred_at
                - timedelta(seconds=1)
            ),
        }
    )

    with pytest.raises(RecordConflictError):
        store.feedback.append(conflict)


def test_same_event_id_different_source(store, event):

    store.feedback.append(event)

    other = event.model_copy(
        update={
            "source_id": "ALTERNATIVE-SOURCE",
        }
    )

    assert store.feedback.append(other) is True

    assert store.feedback.count() == 2


def test_transition_round_trip_and_replay(
    store,
    transition,
):

    assert store.transitions.append(transition) is True

    assert store.transitions.append(transition) is False

    assert store.transitions.get(
        transition.transition_id
    ) == transition

    assert store.transitions.count() == 1


def test_transition_identity_conflict(
    store,
    transition,
):

    store.transitions.append(transition)

    conflict = transition.model_copy(
        update={"expected_state_version": 2}
    )

    with pytest.raises(RecordConflictError):
        store.transitions.append(conflict)


def test_unresolved_event_reference_can_be_persisted(
    store,
    transition,
):

    unresolved = transition.model_copy(
        update={"event_id": "UNKNOWN-EVENT"}
    )

    # Persistence must not imply that the request is authorized.
    assert store.transitions.append(unresolved) is True

    assert store.transitions.get(
        unresolved.transition_id
    ) == unresolved


def test_wrong_record_type_rejected(store, event):

    with pytest.raises(TypeError):
        store.candidates.append(event)


def test_missing_request_returns_none(store):

    assert store.candidates.get(
        "UNKNOWN-CANDIDATE"
    ) is None

    assert store.feedback.get(
        "UNKNOWN-SOURCE",
        "UNKNOWN-EVENT",
    ) is None

    assert store.transitions.get(
        "UNKNOWN-TRANSITION"
    ) is None


def test_stored_request_digest_mismatch(
    connection,
    store,
    candidate,
):

    store.candidates.append(candidate)

    connection.execute(
        """
        UPDATE recommendation_candidates
        SET request_sha256 = ?
        WHERE candidate_id = ?
        """,
        (
            "0" * 64,
            candidate.candidate_id,
        ),
    )

    with pytest.raises(
        RecordIntegrityError,
        match="digest mismatch",
    ):
        store.candidates.get(candidate.candidate_id)


def test_stored_metadata_mismatch(
    connection,
    store,
    candidate,
):

    store.candidates.append(candidate)

    connection.execute(
        """
        UPDATE recommendation_candidates
        SET patient_id = ?
        WHERE candidate_id = ?
        """,
        (
            "DIFFERENT-PATIENT",
            candidate.candidate_id,
        ),
    )

    with pytest.raises(
        RecordIntegrityError,
        match="metadata mismatch",
    ):
        store.candidates.get(candidate.candidate_id)


def test_invalid_persisted_record_schema(
    connection,
    store,
    candidate,
):

    store.candidates.append(candidate)

    connection.execute(
        """
        UPDATE recommendation_candidates
        SET request_json = '{}'
        WHERE candidate_id = ?
        """,
        (candidate.candidate_id,),
    )

    with pytest.raises(
        RecordIntegrityError,
        match="schema validation failed",
    ):
        store.candidates.get(candidate.candidate_id)


def test_internal_append_requires_transaction(
    store,
    candidate,
):

    with pytest.raises(
        TransactionError,
        match="active transaction",
    ):
        store.candidates.append_in_transaction(candidate)


def test_coordinated_request_persistence_rollback(
    connection,
    store,
    candidate,
    event,
    transition,
):

    with pytest.raises(RuntimeError, match="test failure"):

        with write_transaction(connection):

            store.candidates.append_in_transaction(
                candidate
            )

            store.feedback.append_in_transaction(
                event
            )

            store.transitions.append_in_transaction(
                transition
            )

            raise RuntimeError("test failure")

    assert store.candidates.count() == 0
    assert store.feedback.count() == 0
    assert store.transitions.count() == 0


def test_records_survive_reconnection(
    tmp_path,
    candidate,
    event,
    transition,
):

    path = tmp_path / "persistent-requests.sqlite3"

    with database_connection(path) as connection:

        initialize_schema(connection)

        store = RequestStore(connection)

        store.candidates.append(candidate)
        store.feedback.append(event)
        store.transitions.append(transition)

    with database_connection(path) as connection:

        store = RequestStore(connection)

        assert store.candidates.get(
            candidate.candidate_id
        ) == candidate

        assert store.feedback.get(
            event.source_id,
            event.event_id,
        ) == event

        assert store.transitions.get(
            transition.transition_id
        ) == transition


def test_invalid_model_copy_revalidated(
    store,
    candidate,
):

    invalid = candidate.model_copy(
        update={"expected_state_version": 0}
    )

    with pytest.raises(ValidationError):
        store.candidates.append(invalid)

    assert store.candidates.count() == 0
