from datetime import timedelta
from pathlib import Path

import pytest

from sa_dtag.persistence.database import (
    TransactionError,
    database_connection,
)

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.registry_seed import (
    seed_registry_fixtures,
)

from sa_dtag.persistence.state_seed import (
    seed_initial_states,
)

from sa_dtag.persistence.state_store import (
    DigitalTwinStateStore,
    StateConflictError,
    StateInitializationError,
    StateIntegrityError,
    StateNotFoundError,
    StateVersionConflictError,
)

from sa_dtag.schemas.authority import SourceStatus

from sa_dtag.schemas.requests import contract_digest

from sa_dtag.schemas.state import AdmissionOrigin

from sa_dtag.simulation.fixtures import generate_fixture_bundle


ROOT = Path(__file__).resolve().parents[2]

DATASET = (
    ROOT
    / "datasets"
    / "synthetic"
    / "generated"
    / "v1"
)


@pytest.fixture(scope="module")
def bundle():
    return generate_fixture_bundle(ROOT)


@pytest.fixture
def connection(tmp_path):
    path = tmp_path / "state-test.sqlite3"

    with database_connection(path) as connection:
        initialize_schema(connection)
        yield connection


@pytest.fixture
def store(connection):
    return DigitalTwinStateStore(connection)


@pytest.fixture
def state(bundle):
    return bundle["initial_states.json"][0]


def test_initial_state_round_trip(store, state):

    assert store.initialize(state) is True

    assert store.get_current(
        state.patient_id,
        state.domain_id,
    ) == state

    assert store.get_version(
        state.patient_id,
        state.domain_id,
        1,
    ) == state


def test_initial_state_replay(store, state):

    assert store.initialize(state) is True
    assert store.initialize(state) is False

    assert store.count_current_states() == 1
    assert store.count_state_versions() == 1


def test_conflicting_initial_state_rejected(store, state):

    store.initialize(state)

    conflict = state.model_copy(
        update={
            "updated_at": (
                state.updated_at
                + timedelta(minutes=1)
            )
        }
    )

    with pytest.raises(StateConflictError):
        store.initialize(conflict)

    assert store.get_current(
        state.patient_id,
        state.domain_id,
    ) == state


def test_noninitial_state_rejected(store, state):

    updated = state.model_copy(
        update={
            "state_version": 2,
            "last_transition_id": "TEST-TRANSITION",
        }
    )

    with pytest.raises(StateInitializationError):
        store.initialize(updated)

    assert store.count_state_versions() == 0


def test_initial_state_cannot_claim_governed_reference(
    store,
    state,
):
    permission = state.clinical_relevant.permissions[0]

    governed = permission.model_copy(
        update={
            "origin": AdmissionOrigin.GOVERNED_TRANSITION,
            "decision_id": "TEST-DECISION",
        }
    )

    clinical = state.clinical_relevant.model_copy(
        update={
            "permissions": (governed,),
        }
    )

    modified = state.model_copy(
        update={
            "clinical_relevant": clinical,
        }
    )

    with pytest.raises(StateInitializationError):
        store.initialize(modified)


def test_unknown_state(store):

    assert store.get_current(
        "UNKNOWN",
        "UC01",
    ) is None

    assert store.get_version(
        "UNKNOWN",
        "UC01",
        1,
    ) is None

    assert store.history(
        "UNKNOWN",
        "UC01",
    ) == ()


def test_matching_expected_version(store, state):

    store.initialize(state)

    assert store.require_current_version(
        state.patient_id,
        state.domain_id,
        1,
    ) == state


def test_conflicting_expected_version(store, state):

    store.initialize(state)

    with pytest.raises(StateVersionConflictError) as error:

        store.require_current_version(
            state.patient_id,
            state.domain_id,
            2,
        )

    assert error.value.expected_version == 2
    assert error.value.current_version == 1


def test_required_state_not_found(store):

    with pytest.raises(StateNotFoundError):

        store.require_current_version(
            "UNKNOWN",
            "UC01",
            1,
        )


def test_initialization_requires_transaction(store, state):

    with pytest.raises(
        TransactionError,
        match="active transaction",
    ):
        store.initialize_in_transaction(state)


def test_stored_state_digest_mismatch(
    store,
    connection,
    state,
):
    store.initialize(state)

    connection.execute(
        """
        UPDATE digital_twin_states
        SET state_sha256 = ?
        WHERE patient_id = ?
          AND domain_id = ?
        """,
        (
            "0" * 64,
            state.patient_id,
            state.domain_id,
        ),
    )

    with pytest.raises(
        StateIntegrityError,
        match="digest mismatch",
    ):
        store.get_current(
            state.patient_id,
            state.domain_id,
        )


def test_stored_state_metadata_mismatch(
    store,
    connection,
    state,
):
    store.initialize(state)

    profile = state.profile.model_copy(
        update={"patient_id": "DIFFERENT-PATIENT"}
    )

    modified = state.model_copy(
        update={"profile": profile}
    )

    connection.execute(
        """
        UPDATE digital_twin_states
        SET state_json = ?,
            state_sha256 = ?
        WHERE patient_id = ?
          AND domain_id = ?
        """,
        (
            modified.model_dump_json(),
            contract_digest(modified),
            state.patient_id,
            state.domain_id,
        ),
    )

    with pytest.raises(
        StateIntegrityError,
        match="metadata mismatch",
    ):
        store.get_current(
            state.patient_id,
            state.domain_id,
        )


def test_invalid_stored_state_schema(
    store,
    connection,
    state,
):
    store.initialize(state)

    connection.execute(
        """
        UPDATE digital_twin_states
        SET state_json = '{}'
        WHERE patient_id = ?
          AND domain_id = ?
        """,
        (
            state.patient_id,
            state.domain_id,
        ),
    )

    with pytest.raises(
        StateIntegrityError,
        match="schema validation failed",
    ):
        store.get_current(
            state.patient_id,
            state.domain_id,
        )


def test_missing_current_state_pointer(
    store,
    connection,
    state,
):
    store.initialize(state)

    connection.execute(
        """
        DELETE FROM digital_twin_current
        WHERE patient_id = ?
          AND domain_id = ?
        """,
        (
            state.patient_id,
            state.domain_id,
        ),
    )

    with pytest.raises(
        StateIntegrityError,
        match="Missing current state pointer",
    ):
        store.get_current(
            state.patient_id,
            state.domain_id,
        )


def insert_test_snapshot(connection, state, version):
    """
    Insert a deliberately inconsistent snapshot for negative tests.

    This is not a production state update mechanism.
    """

    modified = state.model_copy(
        update={
            "state_version": version,
            "last_transition_id": (
                f"TEST-TRANSITION-{version}"
            ),
        }
    )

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
            modified.patient_id,
            modified.domain_id,
            modified.state_version,
            contract_digest(modified),
            modified.model_dump_json(),
        ),
    )


def test_current_pointer_must_reference_latest_version(
    store,
    connection,
    state,
):
    store.initialize(state)

    insert_test_snapshot(
        connection,
        state,
        2,
    )

    with pytest.raises(
        StateIntegrityError,
        match="latest state version",
    ):
        store.get_current(
            state.patient_id,
            state.domain_id,
        )


def test_state_history_version_gap_detected(
    store,
    connection,
    state,
):
    store.initialize(state)

    insert_test_snapshot(
        connection,
        state,
        3,
    )

    connection.execute(
        """
        UPDATE digital_twin_current
        SET state_version = 3
        WHERE patient_id = ?
          AND domain_id = ?
        """,
        (
            state.patient_id,
            state.domain_id,
        ),
    )

    with pytest.raises(
        StateIntegrityError,
        match="version gap",
    ):
        store.history(
            state.patient_id,
            state.domain_id,
        )


def test_state_seed_requires_registry_baseline(
    connection,
    store,
):
    with pytest.raises(
        StateInitializationError,
        match="Registry baseline",
    ):
        seed_initial_states(
            connection,
            ROOT,
            DATASET,
        )

    assert store.count_current_states() == 0


def test_all_initial_states_seeded(
    connection,
    store,
):
    seed_registry_fixtures(
        connection,
        ROOT,
        DATASET,
    )

    report = seed_initial_states(
        connection,
        ROOT,
        DATASET,
    )

    assert report == {
        "inserted": 8,
        "replayed": 0,
    }

    assert store.count_current_states() == 8
    assert store.count_state_versions() == 8


def test_initial_state_seed_is_idempotent(
    connection,
    store,
):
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

    report = seed_initial_states(
        connection,
        ROOT,
        DATASET,
    )

    assert report == {
        "inserted": 0,
        "replayed": 8,
    }

    assert store.count_current_states() == 8
    assert store.count_state_versions() == 8


def test_state_seed_rolls_back_on_conflict(
    connection,
    store,
    bundle,
):
    seed_registry_fixtures(
        connection,
        ROOT,
        DATASET,
    )

    expected = bundle["initial_states.json"][-1]

    conflicting = expected.model_copy(
        update={
            "updated_at": (
                expected.updated_at
                + timedelta(minutes=1)
            )
        }
    )

    store.initialize(conflicting)

    with pytest.raises(StateConflictError):

        seed_initial_states(
            connection,
            ROOT,
            DATASET,
        )

    assert store.count_current_states() == 1
    assert store.count_state_versions() == 1

    assert store.get_current(
        conflicting.patient_id,
        conflicting.domain_id,
    ) == conflicting


def test_state_seed_rejects_advanced_registry(
    connection,
    store,
    bundle,
):
    seed_registry_fixtures(
        connection,
        ROOT,
        DATASET,
    )

    registry = RegistryStore(connection)

    updated = bundle["sources.json"][0].model_copy(
        update={
            "record_version": 2,
            "status": SourceStatus.INACTIVE,
        }
    )

    registry.sources.append(updated)

    with pytest.raises(
        StateInitializationError,
        match="Registry baseline",
    ):
        seed_initial_states(
            connection,
            ROOT,
            DATASET,
        )

    assert store.count_current_states() == 0


def test_state_persists_across_connections(
    tmp_path,
    state,
):
    path = tmp_path / "persistent-state.sqlite3"

    with database_connection(path) as connection:

        initialize_schema(connection)

        DigitalTwinStateStore(connection).initialize(
            state
        )

    with database_connection(path) as connection:

        initialize_schema(connection)

        retrieved = DigitalTwinStateStore(
            connection
        ).get_current(
            state.patient_id,
            state.domain_id,
        )

        assert retrieved == state
