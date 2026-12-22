"""Immutable request and research record persistence."""

import json
import sqlite3

from pydantic import TypeAdapter
from pydantic import ValidationError

from sa_dtag.persistence.database import (
    TransactionError,
    write_transaction,
)

from sa_dtag.schemas.requests import contract_digest


class RecordPersistenceError(RuntimeError):
    """Base record persistence exception."""


class RecordConflictError(RecordPersistenceError):
    """An existing record identity contains different content."""


class RecordIntegrityError(RecordPersistenceError):
    """A persisted record fails its integrity checks."""


class _ImmutableRecordRepository:
    """
    Internal repository for immutable, schema-validated records.

    SQL identifiers are supplied by predefined repository
    configurations, never by incoming requests.
    """

    def __init__(
        self,
        connection,
        schema,
        record_types,
        table,
        key_columns,
        payload_column,
        metadata_for,
        replay_digest=contract_digest,
    ):
        self.connection = connection
        self.adapter = TypeAdapter(schema)
        self.record_types = record_types

        self.table = table
        self.key_columns = tuple(key_columns)
        self.payload_column = payload_column

        self.metadata_for = metadata_for
        self.replay_digest = replay_digest

    def validate_input(self, record):

        if not isinstance(record, self.record_types):
            raise TypeError(
                f"Unexpected record type: "
                f"{type(record).__name__}"
            )

        return self.adapter.validate_python(
            record.model_dump(mode="json")
        )

    def _decode_record(self, row):

        try:
            record = self.adapter.validate_json(
                row[self.payload_column]
            )

        except (ValidationError, ValueError, TypeError) as exc:

            raise RecordIntegrityError(
                f"Stored schema validation failed: "
                f"{self.table}"
            ) from exc

        metadata = self.metadata_for(record)

        for column, expected_value in metadata.items():

            if row[column] != expected_value:

                if column.endswith("sha256"):
                    raise RecordIntegrityError(
                        f"Stored record digest mismatch: "
                        f"{self.table}.{column}"
                    )

                raise RecordIntegrityError(
                    f"Stored record metadata mismatch: "
                    f"{self.table}.{column}"
                )

        return record

    def get(self, *identity):

        if len(identity) != len(self.key_columns):
            raise ValueError(
                "Incorrect record identity arguments"
            )

        conditions = " AND ".join(
            f"{column} = ?"
            for column in self.key_columns
        )

        row = self.connection.execute(
            f"""
            SELECT *
            FROM {self.table}
            WHERE {conditions}
            """,
            identity,
        ).fetchone()

        if row is None:
            return None

        return self._decode_record(row)

    def count(self) -> int:

        return self.connection.execute(
            f"SELECT COUNT(*) FROM {self.table}"
        ).fetchone()[0]

    def append(self, record) -> bool:
        """
        Persist a record within its own transaction.

        True indicates a new insertion.
        False indicates an exact semantic replay.
        """

        with write_transaction(self.connection):
            return self.append_in_transaction(record)

    def append_in_transaction(self, record) -> bool:

        if not self.connection.in_transaction:
            raise TransactionError(
                "An active transaction is required"
            )

        validated = self.validate_input(record)

        metadata = self.metadata_for(validated)

        identity = tuple(
            metadata[column]
            for column in self.key_columns
        )

        existing = self.get(*identity)

        if existing is not None:

            if (
                self.replay_digest(existing)
                == self.replay_digest(validated)
            ):
                return False

            raise RecordConflictError(
                f"Conflicting record identity: "
                f"{self.table}/{identity}"
            )

        payload = json.dumps(
            validated.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )

        columns = (
            *metadata.keys(),
            self.payload_column,
        )

        values = (
            *metadata.values(),
            payload,
        )

        placeholders = ", ".join(
            "?" for _ in columns
        )

        column_names = ", ".join(columns)

        self.connection.execute(
            f"""
            INSERT INTO {self.table} ({column_names})
            VALUES ({placeholders})
            """,
            values,
        )

        return True
