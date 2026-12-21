"""Versioned SQLite schema migrations for SA-DTAG."""

import hashlib
import json
import sqlite3

from dataclasses import dataclass
from datetime import datetime, timezone

from sa_dtag.persistence.database import write_transaction


class MigrationError(RuntimeError):
    """Raised when schema migration integrity cannot be established."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]

    @property
    def checksum(self) -> str:
        payload = json.dumps(
            {
                "version": self.version,
                "name": self.name,
                "statements": self.statements,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")

        return hashlib.sha256(payload).hexdigest()


def digest_column(name: str) -> str:
    """Generate a SHA-256 digest column for a predefined table."""

    return f"""
        {name} TEXT NOT NULL CHECK (
            length({name}) = 64
            AND {name} NOT GLOB '*[^0-9a-f]*'
        )
    """


def json_column(name: str) -> str:
    """Generate a JSON object column for a predefined table."""

    return f"""
        {name} TEXT NOT NULL CHECK (
            json_valid({name})
            AND json_type({name}) = 'object'
        )
    """


def versioned_registry_sql(
    table_name: str,
    identifier: str,
) -> str:
    """
    Construct a versioned registry table.

    Table and column names are internal migration constants.
    """

    return f"""
        CREATE TABLE {table_name} (
            {identifier} TEXT NOT NULL,
            record_version INTEGER NOT NULL
                CHECK (record_version >= 1),
            {digest_column("record_sha256")},
            {json_column("record_json")},
            PRIMARY KEY (
                {identifier},
                record_version
            )
        ) STRICT
    """


MIGRATION_HISTORY_SQL = f"""
    CREATE TABLE schema_migrations (
        version INTEGER PRIMARY KEY
            CHECK (version >= 1),
        name TEXT NOT NULL UNIQUE,
        {digest_column("migration_sha256")},
        applied_at TEXT NOT NULL
    ) STRICT
"""


INITIAL_SCHEMA = (

    versioned_registry_sql(
        "source_records",
        "source_id",
    ),

    versioned_registry_sql(
        "evidence_records",
        "evidence_id",
    ),

    versioned_registry_sql(
        "verification_records",
        "verification_id",
    ),

    versioned_registry_sql(
        "authorization_records",
        "authorization_id",
    ),

    f"""
    CREATE TABLE digital_twin_states (
        patient_id TEXT NOT NULL,
        domain_id TEXT NOT NULL,
        state_version INTEGER NOT NULL
            CHECK (state_version >= 1),
        {digest_column("state_sha256")},
        {json_column("state_json")},
        PRIMARY KEY (
            patient_id,
            domain_id,
            state_version
        )
    ) STRICT
    """,

    """
    CREATE TABLE digital_twin_current (
        patient_id TEXT NOT NULL,
        domain_id TEXT NOT NULL,
        state_version INTEGER NOT NULL
            CHECK (state_version >= 1),
        PRIMARY KEY (
            patient_id,
            domain_id
        ),
        FOREIGN KEY (
            patient_id,
            domain_id,
            state_version
        ) REFERENCES digital_twin_states (
            patient_id,
            domain_id,
            state_version
        )
    ) STRICT
    """,

    f"""
    CREATE TABLE recommendation_candidates (
        candidate_id TEXT PRIMARY KEY,
        patient_id TEXT NOT NULL,
        domain_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        expected_state_version INTEGER NOT NULL
            CHECK (expected_state_version >= 1),
        {digest_column("request_sha256")},
        {json_column("request_json")}
    ) STRICT
    """,

    f"""
    CREATE TABLE feedback_events (
        source_id TEXT NOT NULL,
        event_id TEXT NOT NULL,
        patient_id TEXT NOT NULL,
        domain_id TEXT NOT NULL,
        {digest_column("event_content_sha256")},
        {digest_column("record_sha256")},
        {json_column("event_json")},
        PRIMARY KEY (
            source_id,
            event_id
        )
    ) STRICT
    """,

    f"""
    CREATE TABLE state_transition_requests (
        transition_id TEXT PRIMARY KEY,
        event_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        patient_id TEXT NOT NULL,
        domain_id TEXT NOT NULL,
        expected_state_version INTEGER NOT NULL
            CHECK (expected_state_version >= 1),
        {digest_column("request_sha256")},
        {json_column("request_json")}
    ) STRICT
    """,

    f"""
    CREATE TABLE governance_decisions (
        decision_id TEXT PRIMARY KEY,
        direction TEXT NOT NULL CHECK (
            direction IN ('OUTBOUND', 'INBOUND')
        ),
        request_id TEXT NOT NULL,
        patient_id TEXT NOT NULL,
        domain_id TEXT NOT NULL,
        outcome TEXT NOT NULL,
        {digest_column("request_sha256")},
        {digest_column("record_sha256")},
        {json_column("record_json")},
        CHECK (
            (
                direction = 'OUTBOUND'
                AND outcome IN (
                    'APPROVE',
                    'DEFER',
                    'REJECT'
                )
            )
            OR
            (
                direction = 'INBOUND'
                AND outcome IN (
                    'AUTHORIZE_UPDATE',
                    'QUARANTINE',
                    'DEFER',
                    'REJECT'
                )
            )
        )
    ) STRICT
    """,

    f"""
    CREATE TABLE execution_records (
        execution_id TEXT PRIMARY KEY,
        direction TEXT NOT NULL CHECK (
            direction IN ('OUTBOUND', 'INBOUND')
        ),
        request_id TEXT NOT NULL,
        patient_id TEXT NOT NULL,
        domain_id TEXT NOT NULL,
        decision_id TEXT,
        status TEXT NOT NULL,
        {digest_column("request_sha256")},
        {digest_column("record_sha256")},
        {json_column("record_json")},
        FOREIGN KEY (decision_id)
            REFERENCES governance_decisions(decision_id)
    ) STRICT
    """,

    """
    CREATE UNIQUE INDEX uq_successful_execution
        ON execution_records (
            direction,
            request_id
        )
        WHERE status IN ('DELIVERED', 'COMMITTED')
    """,

    f"""
    CREATE TABLE committed_transitions (
        transition_id TEXT PRIMARY KEY,
        source_id TEXT NOT NULL,
        event_id TEXT NOT NULL,
        patient_id TEXT NOT NULL,
        domain_id TEXT NOT NULL,
        decision_id TEXT NOT NULL UNIQUE,
        execution_id TEXT NOT NULL UNIQUE,
        state_version_before INTEGER NOT NULL
            CHECK (state_version_before >= 1),
        state_version_after INTEGER NOT NULL,
        {digest_column("event_content_sha256")},
        {digest_column("transition_sha256")},
        committed_at TEXT NOT NULL,

        CHECK (
            state_version_after = state_version_before + 1
        ),

        UNIQUE (
            source_id,
            event_id
        ),

        UNIQUE (
            patient_id,
            domain_id,
            state_version_after
        ),

        FOREIGN KEY (transition_id)
            REFERENCES state_transition_requests(transition_id),

        FOREIGN KEY (source_id, event_id)
            REFERENCES feedback_events(source_id, event_id),

        FOREIGN KEY (decision_id)
            REFERENCES governance_decisions(decision_id),

        FOREIGN KEY (execution_id)
            REFERENCES execution_records(execution_id),

        FOREIGN KEY (
            patient_id,
            domain_id,
            state_version_before
        ) REFERENCES digital_twin_states (
            patient_id,
            domain_id,
            state_version
        ),

        FOREIGN KEY (
            patient_id,
            domain_id,
            state_version_after
        ) REFERENCES digital_twin_states (
            patient_id,
            domain_id,
            state_version
        )
    ) STRICT
    """,

    f"""
    CREATE TABLE audit_records (
        audit_id TEXT PRIMARY KEY,
        category TEXT NOT NULL,
        direction TEXT CHECK (
            direction IS NULL
            OR direction IN ('OUTBOUND', 'INBOUND')
        ),
        request_id TEXT,
        decision_id TEXT,
        execution_id TEXT,
        occurred_at TEXT NOT NULL,
        {json_column("details_json")},
        FOREIGN KEY (decision_id)
            REFERENCES governance_decisions(decision_id),
        FOREIGN KEY (execution_id)
            REFERENCES execution_records(execution_id)
    ) STRICT
    """,

    """
    CREATE INDEX idx_governance_request
        ON governance_decisions (
            direction,
            request_id
        )
    """,

    """
    CREATE INDEX idx_execution_request
        ON execution_records (
            direction,
            request_id
        )
    """,

    """
    CREATE INDEX idx_audit_request
        ON audit_records (
            direction,
            request_id
        )
    """,
)


MIGRATIONS = (
    Migration(
        version=1,
        name="initial_persistence_schema",
        statements=INITIAL_SCHEMA,
    ),
)


REQUIRED_TABLES = frozenset({
    "schema_migrations",
    "source_records",
    "evidence_records",
    "verification_records",
    "authorization_records",
    "digital_twin_states",
    "digital_twin_current",
    "recommendation_candidates",
    "feedback_events",
    "state_transition_requests",
    "governance_decisions",
    "execution_records",
    "committed_transitions",
    "audit_records",
})


def get_schema_version(
    connection: sqlite3.Connection,
) -> int:
    return connection.execute(
        "PRAGMA user_version"
    ).fetchone()[0]


def get_database_tables(
    connection: sqlite3.Connection,
) -> set[str]:
    rows = connection.execute(
        """
        SELECT name
        FROM sqlite_schema
        WHERE type = 'table'
          AND name NOT GLOB 'sqlite_*'
        """
    ).fetchall()

    return {
        row["name"]
        for row in rows
    }


def get_migration_history(
    connection: sqlite3.Connection,
):
    return connection.execute(
        """
        SELECT
            version,
            name,
            migration_sha256,
            applied_at
        FROM schema_migrations
        ORDER BY version
        """
    ).fetchall()


def initialize_schema(
    connection: sqlite3.Connection,
) -> int:
    """
    Apply missing migrations atomically.

    Previously applied migrations must match their original
    versions, names and checksums.
    """

    expected_versions = tuple(
        range(1, len(MIGRATIONS) + 1)
    )

    if tuple(
        migration.version
        for migration in MIGRATIONS
    ) != expected_versions:
        raise MigrationError(
            "Migration versions must be sequential"
        )

    with write_transaction(connection):

        current_version = get_schema_version(connection)

        if current_version > len(MIGRATIONS):
            raise MigrationError(
                f"Unsupported database schema version: "
                f"{current_version}"
            )

        existing_tables = get_database_tables(connection)

        if "schema_migrations" not in existing_tables:
            if existing_tables or current_version != 0:
                raise MigrationError(
                    "Unmanaged database schema detected"
                )

            connection.execute(MIGRATION_HISTORY_SQL)

        history = get_migration_history(connection)

        if len(history) != current_version:
            raise MigrationError(
                "Schema version and migration history mismatch"
            )

        for position, record in enumerate(history):
            migration = MIGRATIONS[position]

            if (
                record["version"] != migration.version
                or record["name"] != migration.name
                or record["migration_sha256"]
                != migration.checksum
            ):
                raise MigrationError(
                    f"Migration history integrity mismatch "
                    f"at version {migration.version}"
                )

        for migration in MIGRATIONS[current_version:]:

            # Individual statements preserve explicit
            # transaction control. Do not use executescript().
            for statement in migration.statements:
                connection.execute(statement)

            connection.execute(
                """
                INSERT INTO schema_migrations (
                    version,
                    name,
                    migration_sha256,
                    applied_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    migration.version,
                    migration.name,
                    migration.checksum,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

            connection.execute(
                f"PRAGMA user_version = {migration.version}"
            )

        missing_tables = (
            REQUIRED_TABLES
            - get_database_tables(connection)
        )

        if missing_tables:
            raise MigrationError(
                f"Required database tables missing: "
                f"{sorted(missing_tables)}"
            )

        violations = connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

        if violations:
            raise MigrationError(
                "Database contains foreign key violations"
            )

        return get_schema_version(connection)
