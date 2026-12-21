"""SQLite connection and transaction foundation for SA-DTAG."""

import sqlite3

from contextlib import contextmanager
from pathlib import Path


DEFAULT_BUSY_TIMEOUT_MS = 5000


class DatabaseConfigurationError(RuntimeError):
    """Raised when the required database configuration cannot be established."""


class TransactionError(RuntimeError):
    """Raised when an invalid transaction operation is attempted."""


def connect_database(
    database_path: str | Path,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> sqlite3.Connection:
    """
    Open a filesystem-backed SQLite database connection.

    Connections use explicit transaction control.
    """

    if (
        type(busy_timeout_ms) is not int
        or not 1 <= busy_timeout_ms <= 60000
    ):
        raise ValueError(
            "busy_timeout_ms must be an integer between 1 and 60000"
        )

    if str(database_path) == ":memory:":
        raise ValueError(
            "A filesystem-backed database is required"
        )

    path = Path(database_path).expanduser().resolve()

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    connection = sqlite3.connect(
        str(path),
        timeout=busy_timeout_ms / 1000,
        isolation_level=None,
        autocommit=sqlite3.LEGACY_TRANSACTION_CONTROL,
    )

    try:
        connection.row_factory = sqlite3.Row

        connection.execute(
            "PRAGMA foreign_keys = ON"
        )

        connection.execute(
            f"PRAGMA busy_timeout = {busy_timeout_ms}"
        )

        journal_mode = connection.execute(
            "PRAGMA journal_mode = WAL"
        ).fetchone()[0]

        if journal_mode.lower() != "wal":
            raise DatabaseConfigurationError(
                f"Required WAL mode unavailable: {journal_mode}"
            )

        connection.execute(
            "PRAGMA synchronous = FULL"
        )

        foreign_keys = connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0]

        if foreign_keys != 1:
            raise DatabaseConfigurationError(
                "Foreign key enforcement could not be enabled"
            )

    except BaseException:
        connection.close()
        raise

    return connection


@contextmanager
def database_connection(
    database_path: str | Path,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
):
    """Provide a database connection and guarantee its closure."""

    connection = connect_database(
        database_path,
        busy_timeout_ms,
    )

    try:
        yield connection
    finally:
        connection.close()


@contextmanager
def write_transaction(connection: sqlite3.Connection):
    """
    Execute a coordinated write transaction.

    Commit on successful completion and roll back on failure.

    Nested transactions and caller-managed transaction completion
    are not supported.
    """

    if connection.in_transaction:
        raise TransactionError(
            "Nested write transactions are not supported"
        )

    connection.execute("BEGIN IMMEDIATE")

    try:
        yield connection

        if not connection.in_transaction:
            raise TransactionError(
                "Transaction ended outside the transaction manager"
            )

        connection.commit()

    except BaseException:
        if connection.in_transaction:
            connection.rollback()

        raise
