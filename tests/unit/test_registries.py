import json

from datetime import timedelta
from pathlib import Path

import pytest

from sa_dtag.persistence.database import (
    TransactionError,
    database_connection,
)

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.registries import (
    RegistryConflictError,
    RegistryIntegrityError,
    RegistryStore,
    RegistryVersionError,
)

from sa_dtag.persistence.registry_seed import (
    seed_registry_fixtures,
)

from sa_dtag.schemas.authority import SourceStatus

from sa_dtag.schemas.requests import contract_digest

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
    path = tmp_path / "registry-test.sqlite3"

    with database_connection(path) as connection:
        initialize_schema(connection)
        yield connection


@pytest.fixture
def store(connection):
    return RegistryStore(connection)


@pytest.mark.parametrize(
    "registry_name, filename, identifier",
    [
        (
            "sources",
            "sources.json",
            "source_id",
        ),
        (
            "evidence",
            "evidence.json",
            "evidence_id",
        ),
        (
            "verification",
            "verification.json",
            "verification_id",
        ),
        (
            "authorizations",
            "authorizations.json",
            "authorization_id",
        ),
    ],
)
def test_registry_round_trip(
    store,
    bundle,
    registry_name,
    filename,
    identifier,
):
    registry = getattr(store, registry_name)

    record = bundle[filename][0]

    record_id = getattr(record, identifier)

    assert registry.append(record) is True

    assert registry.get_latest(record_id) == record

    assert registry.get_version(
        record_id,
        1,
    ) == record


def test_exact_replay_does_not_insert_duplicate(
    store,
    bundle,
):
    record = bundle["sources.json"][0]

    assert store.sources.append(record) is True
    assert store.sources.append(record) is False

    assert store.sources.count_versions() == 1


def test_sequential_version_preserves_history(store, bundle):
    original = bundle["sources.json"][0]

    updated = original.model_copy(
        update={
            "record_version": 2,
            "status": SourceStatus.INACTIVE,
        }
    )

    store.sources.append(original)
    store.sources.append(updated)

    assert store.sources.get_latest(
        original.source_id
    ) == updated

    assert store.sources.get_version(
        original.source_id,
        1,
    ) == original

    assert store.sources.history(
        original.source_id
    ) == (original, updated)

    assert store.sources.append(original) is False

    assert store.sources.get_latest(
        original.source_id
    ) == updated


def test_conflicting_existing_version_rejected(store, bundle):
    original = bundle["sources.json"][0]

    conflict = original.model_copy(
        update={
            "status": SourceStatus.INACTIVE,
        }
    )

    store.sources.append(original)

    with pytest.raises(RegistryConflictError):
        store.sources.append(conflict)

    assert store.sources.get_latest(
        original.source_id
    ) == original


def test_first_version_must_be_one(store, bundle):
    record = bundle["sources.json"][0].model_copy(
        update={"record_version": 2}
    )

    with pytest.raises(RegistryVersionError):
        store.sources.append(record)

    assert store.sources.count_versions() == 0


def test_skipped_version_rejected(store, bundle):
    record = bundle["sources.json"][0]

    store.sources.append(record)

    skipped = record.model_copy(
        update={"record_version": 3}
    )

    with pytest.raises(RegistryVersionError):
        store.sources.append(skipped)

    assert store.sources.count_versions() == 1


def test_unknown_registry_identity(store):
    assert store.sources.get_latest(
        "UNKNOWN-SOURCE"
    ) is None

    assert store.sources.get_version(
        "UNKNOWN-SOURCE",
        1,
    ) is None

    assert store.sources.history(
        "UNKNOWN-SOURCE"
    ) == ()


def test_wrong_registry_record_type_rejected(store, bundle):
    evidence = bundle["evidence.json"][0]

    with pytest.raises(TypeError):
        store.sources.append(evidence)


def test_stored_digest_mismatch_detected(
    store,
    connection,
    bundle,
):
    record = bundle["sources.json"][0]

    store.sources.append(record)

    connection.execute(
        """
        UPDATE source_records
        SET record_sha256 = ?
        WHERE source_id = ?
        """,
        (
            "0" * 64,
            record.source_id,
        ),
    )

    with pytest.raises(
        RegistryIntegrityError,
        match="digest mismatch",
    ):
        store.sources.get_latest(record.source_id)


def test_stored_metadata_mismatch_detected(
    store,
    connection,
    bundle,
):
    record = bundle["sources.json"][0]

    store.sources.append(record)

    modified = record.model_copy(
        update={
            "source_id": "DIFFERENT-SOURCE",
        }
    )

    connection.execute(
        """
        UPDATE source_records
        SET record_json = ?,
            record_sha256 = ?
        WHERE source_id = ?
        """,
        (
            modified.model_dump_json(),
            contract_digest(modified),
            record.source_id,
        ),
    )

    with pytest.raises(
        RegistryIntegrityError,
        match="metadata mismatch",
    ):
        store.sources.get_latest(record.source_id)


def test_invalid_stored_schema_detected(
    store,
    connection,
    bundle,
):
    record = bundle["sources.json"][0]

    store.sources.append(record)

    connection.execute(
        """
        UPDATE source_records
        SET record_json = ?
        WHERE source_id = ?
        """,
        (
            "{}",
            record.source_id,
        ),
    )

    with pytest.raises(
        RegistryIntegrityError,
        match="schema validation failed",
    ):
        store.sources.get_latest(record.source_id)


def test_persisted_history_gap_detected(
    store,
    connection,
    bundle,
):
    record = bundle["sources.json"][0]

    store.sources.append(record)

    skipped = record.model_copy(
        update={"record_version": 3}
    )

    connection.execute(
        """
        INSERT INTO source_records (
            source_id,
            record_version,
            record_sha256,
            record_json
        )
        VALUES (?, ?, ?, ?)
        """,
        (
            skipped.source_id,
            skipped.record_version,
            contract_digest(skipped),
            skipped.model_dump_json(),
        ),
    )

    with pytest.raises(
        RegistryIntegrityError,
        match="version gap",
    ):
        store.sources.get_latest(record.source_id)


def test_internal_append_requires_transaction(store, bundle):
    record = bundle["sources.json"][0]

    with pytest.raises(
        TransactionError,
        match="active transaction",
    ):
        store.sources.append_in_transaction(record)


def test_registry_fixture_initialization(connection):
    report = seed_registry_fixtures(
        connection,
        ROOT,
        DATASET,
    )

    assert report == {
        "sources": {
            "inserted": 22,
            "replayed": 0,
        },
        "evidence": {
            "inserted": 2,
            "replayed": 0,
        },
        "verification": {
            "inserted": 2,
            "replayed": 0,
        },
        "authorizations": {
            "inserted": 8,
            "replayed": 0,
        },
    }


def test_registry_fixture_initialization_is_idempotent(
    connection,
):
    seed_registry_fixtures(
        connection,
        ROOT,
        DATASET,
    )

    report = seed_registry_fixtures(
        connection,
        ROOT,
        DATASET,
    )

    assert sum(
        result["inserted"]
        for result in report.values()
    ) == 0

    assert sum(
        result["replayed"]
        for result in report.values()
    ) == 34

    store = RegistryStore(connection)

    assert store.sources.count_versions() == 22
    assert store.evidence.count_versions() == 2
    assert store.verification.count_versions() == 2
    assert store.authorizations.count_versions() == 8


def test_registry_initialization_rolls_back_on_conflict(
    connection,
    store,
    bundle,
):
    authorization = bundle["authorizations.json"][0]

    conflicting_record = authorization.model_copy(
        update={
            "expires_at": (
                authorization.expires_at
                + timedelta(hours=1)
            )
        }
    )

    store.authorizations.append(conflicting_record)

    with pytest.raises(RegistryConflictError):
        seed_registry_fixtures(
            connection,
            ROOT,
            DATASET,
        )

    assert store.sources.count_versions() == 0
    assert store.evidence.count_versions() == 0
    assert store.verification.count_versions() == 0

    assert store.authorizations.count_versions() == 1

    assert store.authorizations.get_latest(
        authorization.authorization_id
    ) == conflicting_record


def test_registry_records_survive_reconnection(
    tmp_path,
    bundle,
):
    path = tmp_path / "persistent-registry.sqlite3"

    record = bundle["sources.json"][0]

    with database_connection(path) as connection:
        initialize_schema(connection)
        store = RegistryStore(connection)
        store.sources.append(record)

    with database_connection(path) as connection:
        initialize_schema(connection)
        store = RegistryStore(connection)

        assert store.sources.get_latest(
            record.source_id
        ) == record
