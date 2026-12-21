import sqlite3

import pytest

from sa_dtag.persistence.database import (
    TransactionError,
    connect_database,
    database_connection,
    write_transaction,
)


def create_test_table(connection):
    connection.execute(
        """
        CREATE TABLE test_records (
            record_id INTEGER PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )


def test_database_file_and_parent_created(tmp_path):
    path = tmp_path / "nested" / "research.sqlite3"

    with database_connection(path):
        assert path.is_file()


def test_required_database_settings(tmp_path):
    path = tmp_path / "research.sqlite3"

    with database_connection(path) as connection:
        assert connection.execute(
            "PRAGMA journal_mode"
        ).fetchone()[0] == "wal"

        assert connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0] == 1

        assert connection.execute(
            "PRAGMA synchronous"
        ).fetchone()[0] == 2

        assert connection.execute(
            "PRAGMA busy_timeout"
        ).fetchone()[0] == 5000

        assert connection.isolation_level is None


def test_named_row_access(tmp_path):
    with database_connection(
        tmp_path / "research.sqlite3"
    ) as connection:
        row = connection.execute(
            "SELECT 42 AS example_value"
        ).fetchone()

        assert isinstance(row, sqlite3.Row)
        assert row["example_value"] == 42


def test_invalid_busy_timeout_rejected(tmp_path):
    path = tmp_path / "research.sqlite3"

    for invalid_value in (0, -1, 60001, True, "5000"):
        with pytest.raises(ValueError):
            connect_database(
                path,
                busy_timeout_ms=invalid_value,
            )


def test_in_memory_database_rejected():
    with pytest.raises(
        ValueError,
        match="filesystem-backed database",
    ):
        connect_database(":memory:")


def test_connection_closed_after_context(tmp_path):
    with database_connection(
        tmp_path / "research.sqlite3"
    ) as connection:
        assert connection.execute(
            "SELECT 1"
        ).fetchone()[0] == 1

    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


def test_successful_transaction_committed(tmp_path):
    path = tmp_path / "research.sqlite3"

    with database_connection(path) as connection:
        create_test_table(connection)

        with write_transaction(connection):
            connection.execute(
                "INSERT INTO test_records VALUES (?, ?)",
                (1, "committed"),
            )

        assert not connection.in_transaction

        row = connection.execute(
            "SELECT value FROM test_records WHERE record_id = 1"
        ).fetchone()

        assert row["value"] == "committed"


def test_failed_transaction_rolled_back(tmp_path):
    path = tmp_path / "research.sqlite3"

    with database_connection(path) as connection:
        create_test_table(connection)

        with pytest.raises(
            RuntimeError,
            match="simulated failure",
        ):
            with write_transaction(connection):
                connection.execute(
                    "INSERT INTO test_records VALUES (?, ?)",
                    (1, "temporary"),
                )

                raise RuntimeError("simulated failure")

        assert not connection.in_transaction

        count = connection.execute(
            "SELECT COUNT(*) FROM test_records"
        ).fetchone()[0]

        assert count == 0


def test_foreign_key_failure_rolls_back_bundle(tmp_path):
    path = tmp_path / "research.sqlite3"

    with database_connection(path) as connection:
        connection.execute(
            """
            CREATE TABLE parent (
                parent_id INTEGER PRIMARY KEY
            )
            """
        )

        connection.execute(
            """
            CREATE TABLE child (
                child_id INTEGER PRIMARY KEY,
                parent_id INTEGER NOT NULL,
                FOREIGN KEY (parent_id)
                    REFERENCES parent(parent_id)
            )
            """
        )

        with pytest.raises(sqlite3.IntegrityError):
            with write_transaction(connection):
                connection.execute(
                    "INSERT INTO parent VALUES (1)"
                )

                connection.execute(
                    "INSERT INTO child VALUES (1, 999)"
                )

        parent_count = connection.execute(
            "SELECT COUNT(*) FROM parent"
        ).fetchone()[0]

        child_count = connection.execute(
            "SELECT COUNT(*) FROM child"
        ).fetchone()[0]

        assert parent_count == 0
        assert child_count == 0
        assert not connection.in_transaction


def test_nested_transaction_rejected(tmp_path):
    path = tmp_path / "research.sqlite3"

    with database_connection(path) as connection:
        create_test_table(connection)

        with write_transaction(connection):
            with pytest.raises(
                TransactionError,
                match="Nested write transactions",
            ):
                with write_transaction(connection):
                    pass

            connection.execute(
                "INSERT INTO test_records VALUES (?, ?)",
                (1, "outer transaction"),
            )

        assert connection.execute(
            "SELECT COUNT(*) FROM test_records"
        ).fetchone()[0] == 1


def test_committed_data_persists_across_connections(tmp_path):
    path = tmp_path / "research.sqlite3"

    with database_connection(path) as connection:
        create_test_table(connection)

        with write_transaction(connection):
            connection.execute(
                "INSERT INTO test_records VALUES (?, ?)",
                (1, "persistent"),
            )

    with database_connection(path) as connection:
        row = connection.execute(
            "SELECT value FROM test_records WHERE record_id = 1"
        ).fetchone()

        assert row["value"] == "persistent"


def test_concurrent_writer_contention(tmp_path):
    path = tmp_path / "research.sqlite3"

    with database_connection(path) as first:
        create_test_table(first)

        with database_connection(
            path,
            busy_timeout_ms=50,
        ) as second:

            with write_transaction(first):
                first.execute(
                    "INSERT INTO test_records VALUES (?, ?)",
                    (1, "first writer"),
                )

                with pytest.raises(
                    sqlite3.OperationalError,
                    match="locked",
                ):
                    with write_transaction(second):
                        pass

                assert not second.in_transaction

            with write_transaction(second):
                second.execute(
                    "INSERT INTO test_records VALUES (?, ?)",
                    (2, "second writer"),
                )

            assert second.execute(
                "SELECT COUNT(*) FROM test_records"
            ).fetchone()[0] == 2
