from __future__ import annotations

import json

from pathlib import Path

import pytest

from sa_dtag.governance.registry_resolution import (
    RegistryResolutionError,
    RegistryResolver,
    ResolutionStatus,
    registry_resolution_scope,
)

from sa_dtag.persistence.database import (
    connect_database,
    write_transaction,
)

from sa_dtag.persistence.migrations import (
    initialize_schema,
)

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    EvidenceRecord,
    SourceRecord,
    VerificationRecord,
)

from sa_dtag.schemas.governance import RegistryKind

from sa_dtag.schemas.requests import contract_digest


ROOT = Path(__file__).resolve().parents[2]

DATASET = (
    ROOT
    / "datasets"
    / "synthetic"
    / "generated"
    / "v1"
)


REGISTRY_FIXTURES = (
    (
        RegistryKind.SOURCE,
        "sources.json",
        "sources",
        SourceRecord,
        "source_id",
    ),
    (
        RegistryKind.EVIDENCE,
        "evidence.json",
        "evidence",
        EvidenceRecord,
        "evidence_id",
    ),
    (
        RegistryKind.VERIFICATION,
        "verification.json",
        "verification",
        VerificationRecord,
        "verification_id",
    ),
    (
        RegistryKind.AUTHORIZATION,
        "authorizations.json",
        "authorizations",
        AuthorizationRecord,
        "authorization_id",
    ),
)


@pytest.fixture
def connection(tmp_path):

    conn = connect_database(
        tmp_path / "registry_resolution.sqlite3"
    )

    initialize_schema(conn)

    try:
        yield conn

    finally:
        conn.close()


@pytest.fixture
def seeded(connection):

    store = RegistryStore(connection)

    first_records = {}

    with write_transaction(connection):

        for (
            kind,
            filename,
            repository_name,
            model,
            identity_field,
        ) in REGISTRY_FIXTURES:

            records = json.loads(
                (DATASET / filename).read_text(
                    encoding="utf-8"
                )
            )

            repository = getattr(
                store,
                repository_name,
            )

            for index, item in enumerate(records):

                record = model.model_validate(item)

                repository.append_in_transaction(record)

                if index == 0:

                    first_records[kind] = (
                        getattr(record, identity_field),
                        record,
                    )

    return first_records


@pytest.mark.parametrize(
    "kind",
    list(RegistryKind),
)
def test_independent_registry_resolution(
    connection,
    seeded,
    kind,
):

    record_id, expected = seeded[kind]

    with write_transaction(connection):

        with registry_resolution_scope(connection) as resolver:

            result = resolver.resolve(
                kind,
                record_id,
            )

            assert result.status == ResolutionStatus.FOUND

            assert result.record == expected

            assert result.binding is not None

            assert result.binding.registry == kind

            assert result.binding.record_id == record_id

            assert (
                result.binding.record_version
                == expected.record_version
            )

            assert (
                result.binding.record_sha256
                == contract_digest(expected)
            )


@pytest.mark.parametrize(
    "kind",
    list(RegistryKind),
)
def test_missing_registry_record(
    connection,
    kind,
):

    with write_transaction(connection):

        with registry_resolution_scope(connection) as resolver:

            result = resolver.resolve(
                kind,
                "UNKNOWN-RECORD-001",
            )

            assert result.status == ResolutionStatus.NOT_FOUND

            assert result.record is None

            assert result.binding is None

            assert resolver.bindings() == ()


@pytest.mark.parametrize(
    "kind",
    list(RegistryKind),
)
def test_absent_registry_reference(
    connection,
    kind,
):

    with write_transaction(connection):

        with registry_resolution_scope(connection) as resolver:

            result = resolver.resolve(
                kind,
                None,
            )

            assert (
                result.status
                == ResolutionStatus.ABSENT_REFERENCE
            )

            assert result.record_id is None

            assert result.record is None

            assert result.binding is None

            assert resolver.bindings() == ()


def test_repeated_resolution_preserves_binding(
    connection,
    seeded,
):

    source_id, _ = seeded[RegistryKind.SOURCE]

    with write_transaction(connection):

        with registry_resolution_scope(connection) as resolver:

            first = resolver.source(source_id)

            second = resolver.source(source_id)

            assert first is second

            assert resolver.bindings() == (
                first.binding,
            )


def test_lazy_resolution(
    connection,
    seeded,
):

    source_id, _ = seeded[RegistryKind.SOURCE]

    with write_transaction(connection):

        with registry_resolution_scope(connection) as resolver:

            assert resolver.bindings() == ()

            resolver.source(source_id)

            bindings = resolver.bindings()

            assert len(bindings) == 1

            assert (
                bindings[0].registry
                == RegistryKind.SOURCE
            )


def test_deterministic_binding_order(
    connection,
    seeded,
):

    with write_transaction(connection):

        with registry_resolution_scope(connection) as resolver:

            for kind in reversed(list(RegistryKind)):

                record_id, _ = seeded[kind]

                resolver.resolve(kind, record_id)

            bindings = resolver.bindings()

            assert len(bindings) == 4

            keys = [
                (
                    binding.registry.value,
                    binding.record_id,
                )
                for binding in bindings
            ]

            assert keys == sorted(keys)


def test_transaction_required(connection):

    assert not connection.in_transaction

    with pytest.raises(RegistryResolutionError):

        RegistryResolver(connection)


def test_closed_scope_rejected(
    connection,
    seeded,
):

    source_id, _ = seeded[RegistryKind.SOURCE]

    with write_transaction(connection):

        with registry_resolution_scope(connection) as resolver:

            resolver.source(source_id)

        with pytest.raises(RegistryResolutionError):

            resolver.source(source_id)

        with pytest.raises(RegistryResolutionError):

            resolver.bindings()


def test_fresh_evaluation_resolves_new_record(
    connection,
):

    item = json.loads(
        (DATASET / "sources.json").read_text(
            encoding="utf-8"
        )
    )[0]

    record = SourceRecord.model_validate(item)

    with write_transaction(connection):

        with registry_resolution_scope(connection) as resolver:

            result = resolver.source(record.source_id)

            assert result.status == ResolutionStatus.NOT_FOUND

    store = RegistryStore(connection)

    store.sources.append(record)

    with write_transaction(connection):

        with registry_resolution_scope(connection) as resolver:

            result = resolver.source(record.source_id)

            assert result.status == ResolutionStatus.FOUND

            assert result.record == record


def test_unsupported_registry_kind_rejected(
    connection,
):

    with write_transaction(connection):

        with registry_resolution_scope(connection) as resolver:

            with pytest.raises(RegistryResolutionError):

                resolver.resolve(
                    "UNSUPPORTED",
                    "TEST-001",
                )


def test_registry_failure_propagates(
    connection,
    monkeypatch,
):

    repository_type = type(
        RegistryStore(connection).sources
    )

    def fail_lookup(self, record_id):

        raise RuntimeError(
            "Simulated registry retrieval failure"
        )

    monkeypatch.setattr(
        repository_type,
        "get_latest",
        fail_lookup,
    )

    with write_transaction(connection):

        with registry_resolution_scope(connection) as resolver:

            with pytest.raises(
                RuntimeError,
                match="Simulated registry retrieval failure",
            ):

                resolver.source("TEST-SOURCE-001")

            assert resolver.bindings() == ()
