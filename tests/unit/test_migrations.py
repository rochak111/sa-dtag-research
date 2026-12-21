import sqlite3

import pytest

from sa_dtag.persistence.database import database_connection
from sa_dtag.persistence import migrations

from sa_dtag.persistence.migrations import (
    Migration,
    MigrationError,
    REQUIRED_TABLES,
    get_database_tables,
    get_migration_history,
    get_schema_version,
    initialize_schema,
)


@pytest.fixture
def connection(tmp_path):
    path = tmp_path / "schema-test.sqlite3"

    with database_connection(path) as connection:
        yield connection


def test_initial_schema_creation(connection):
    assert get_schema_version(connection) == 0

    assert initialize_schema(connection) == 1

    assert get_database_tables(connection) == REQUIRED_TABLES

    assert len(get_migration_history(connection)) == 1


def test_repeated_initialization_is_idempotent(connection):
    initialize_schema(connection)

    first_history = [
        tuple(row)
        for row in get_migration_history(connection)
    ]

    initialize_schema(connection)

    second_history = [
        tuple(row)
        for row in get_migration_history(connection)
    ]

    assert first_history == second_history
    assert get_schema_version(connection) == 1


def test_modified_migration_checksum_rejected(connection):
    initialize_schema(connection)

    connection.execute(
        """
        UPDATE schema_migrations
        SET migration_sha256 = ?
        WHERE version = 1
        """,
        ("0" * 64,),
    )

    with pytest.raises(
        MigrationError,
        match="Migration history integrity mismatch",
    ):
        initialize_schema(connection)


def test_unsupported_future_schema_version(connection):
    initialize_schema(connection)

    connection.execute("PRAGMA user_version = 99")

    with pytest.raises(
        MigrationError,
        match="Unsupported database schema version",
    ):
        initialize_schema(connection)


def test_schema_history_version_mismatch(connection):
    initialize_schema(connection)

    connection.execute("PRAGMA user_version = 0")

    with pytest.raises(
        MigrationError,
        match="Schema version and migration history mismatch",
    ):
        initialize_schema(connection)


def test_unmanaged_database_rejected(connection):
    connection.execute(
        "CREATE TABLE unrelated_data (id INTEGER)"
    )

    with pytest.raises(
        MigrationError,
        match="Unmanaged database schema",
    ):
        initialize_schema(connection)


def test_failed_migration_rolls_back(connection, monkeypatch):
    original = migrations.MIGRATIONS[0]

    broken_migration = Migration(
        version=1,
        name=original.name,
        statements=(
            *original.statements,
            "CREATE TABLE invalid_sql (",
        ),
    )

    monkeypatch.setattr(
        migrations,
        "MIGRATIONS",
        (broken_migration,),
    )

    with pytest.raises(sqlite3.DatabaseError):
        initialize_schema(connection)

    assert get_schema_version(connection) == 0
    assert get_database_tables(connection) == set()
    assert not connection.in_transaction


def test_invalid_state_version_rejected(connection):
    initialize_schema(connection)

    with pytest.raises(sqlite3.IntegrityError):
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
            ("P001", "UC01", 0, "a" * 64, "{}"),
        )


def test_invalid_current_state_reference_rejected(connection):
    initialize_schema(connection)

    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            """
            INSERT INTO digital_twin_current (
                patient_id,
                domain_id,
                state_version
            )
            VALUES (?, ?, ?)
            """,
            ("P001", "UC01", 1),
        )


def test_duplicate_registry_version_rejected(connection):
    initialize_schema(connection)

    statement = """
        INSERT INTO source_records (
            source_id,
            record_version,
            record_sha256,
            record_json
        )
        VALUES (?, ?, ?, ?)
    """

    record = ("SOURCE-001", 1, "a" * 64, "{}")

    connection.execute(statement, record)

    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(statement, record)


def test_invalid_digest_rejected(connection):
    initialize_schema(connection)

    with pytest.raises(sqlite3.IntegrityError):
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
            ("SOURCE-001", 1, "INVALID", "{}"),
        )


def test_non_object_json_rejected(connection):
    initialize_schema(connection)

    with pytest.raises(sqlite3.IntegrityError):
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
            ("SOURCE-001", 1, "a" * 64, "[]"),
        )


def test_duplicate_feedback_event_rejected(connection):
    initialize_schema(connection)

    statement = """
        INSERT INTO feedback_events (
            source_id,
            event_id,
            patient_id,
            domain_id,
            event_content_sha256,
            record_sha256,
            event_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """

    record = (
        "SOURCE-001",
        "EVENT-001",
        "P001",
        "UC01",
        "a" * 64,
        "b" * 64,
        "{}",
    )

    connection.execute(statement, record)

    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(statement, record)


def test_missing_required_table_detected(connection):
    initialize_schema(connection)

    connection.execute(
        "DROP TABLE evidence_records"
    )

    with pytest.raises(
        MigrationError,
        match="Required database tables missing",
    ):
        initialize_schema(connection)
