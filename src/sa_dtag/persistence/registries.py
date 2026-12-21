"""Versioned persistence repositories for SA-DTAG registries."""

import json
import sqlite3

from typing import Generic, TypeVar

from pydantic import ValidationError

from sa_dtag.schemas.common import BaseContract

from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    EvidenceRecord,
    SourceRecord,
    VerificationRecord,
)

from sa_dtag.schemas.requests import contract_digest

from sa_dtag.persistence.database import (
    TransactionError,
    write_transaction,
)


class RegistryError(RuntimeError):
    """Base exception for registry persistence errors."""


class RegistryConflictError(RegistryError):
    """An existing identifier and version contain different content."""


class RegistryVersionError(RegistryError):
    """A proposed record version is not sequential."""


class RegistryIntegrityError(RegistryError):
    """A persisted registry record is inconsistent or corrupted."""


RecordType = TypeVar(
    "RecordType",
    bound=BaseContract,
)


class _VersionedRegistry(Generic[RecordType]):
    """
    Repository for append-only, versioned registry records.

    Table names and identifier columns are internal constants
    supplied by RegistryStore.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        schema: type[RecordType],
        table: str,
        identifier: str,
    ):
        self.connection = connection
        self.schema = schema
        self.table = table
        self.identifier = identifier

    def _validate_input(
        self,
        record: RecordType,
    ) -> RecordType:
        if not isinstance(record, self.schema):
            raise TypeError(
                f"Expected {self.schema.__name__}, "
                f"received {type(record).__name__}"
            )

        # Perform full schema validation instead of assuming that
        # every supplied model was previously validated correctly.
        return self.schema.model_validate(
            record.model_dump(mode="json")
        )

    def _decode_record(
        self,
        row: sqlite3.Row,
    ) -> RecordType:
        try:
            record = self.schema.model_validate_json(
                row["record_json"]
            )

        except (ValidationError, ValueError, TypeError) as exc:
            raise RegistryIntegrityError(
                f"Stored schema validation failed in {self.table}"
            ) from exc

        record_id = getattr(record, self.identifier)

        if (
            record_id != row[self.identifier]
            or record.record_version != row["record_version"]
        ):
            raise RegistryIntegrityError(
                f"Stored record metadata mismatch: "
                f"{self.table}/{record_id}"
            )

        digest = contract_digest(record)

        if digest != row["record_sha256"]:
            raise RegistryIntegrityError(
                f"Stored record digest mismatch: "
                f"{self.table}/{record_id}"
            )

        return record

    def get_version(
        self,
        record_id: str,
        record_version: int,
    ) -> RecordType | None:
        if (
            type(record_version) is not int
            or record_version < 1
        ):
            raise ValueError(
                "record_version must be a positive integer"
            )

        row = self.connection.execute(
            f"""
            SELECT
                {self.identifier},
                record_version,
                record_sha256,
                record_json
            FROM {self.table}
            WHERE {self.identifier} = ?
              AND record_version = ?
            """,
            (
                record_id,
                record_version,
            ),
        ).fetchone()

        if row is None:
            return None

        return self._decode_record(row)

    def history(
        self,
        record_id: str,
    ) -> tuple[RecordType, ...]:
        rows = self.connection.execute(
            f"""
            SELECT
                {self.identifier},
                record_version,
                record_sha256,
                record_json
            FROM {self.table}
            WHERE {self.identifier} = ?
            ORDER BY record_version
            """,
            (record_id,),
        ).fetchall()

        records = []

        for expected_version, row in enumerate(
            rows,
            start=1,
        ):
            if row["record_version"] != expected_version:
                raise RegistryIntegrityError(
                    f"Registry history contains a version gap: "
                    f"{self.table}/{record_id}"
                )

            records.append(
                self._decode_record(row)
            )

        return tuple(records)

    def get_latest(
        self,
        record_id: str,
    ) -> RecordType | None:
        records = self.history(record_id)

        if not records:
            return None

        return records[-1]

    def count_versions(self) -> int:
        """Count all persisted versions, not distinct identifiers."""

        return self.connection.execute(
            f"SELECT COUNT(*) FROM {self.table}"
        ).fetchone()[0]

    def append(
        self,
        record: RecordType,
    ) -> bool:
        """
        Register a new version in its own write transaction.

        Returns True when inserted and False for an exact replay.
        """

        with write_transaction(self.connection):
            return self.append_in_transaction(record)

    def append_in_transaction(
        self,
        record: RecordType,
    ) -> bool:
        """
        Register a record within an existing caller-managed
        transaction.

        Intended for coordinated persistence operations.
        """

        if not self.connection.in_transaction:
            raise TransactionError(
                "An active transaction is required"
            )

        validated = self._validate_input(record)

        record_id = getattr(
            validated,
            self.identifier,
        )

        version = validated.record_version

        digest = contract_digest(validated)

        history = self.history(record_id)

        # Existing versions must never be overwritten.
        if version <= len(history):
            existing = history[version - 1]

            if contract_digest(existing) == digest:
                return False

            raise RegistryConflictError(
                f"Conflicting registry version: "
                f"{self.table}/{record_id}/v{version}"
            )

        expected_version = len(history) + 1

        if version != expected_version:
            raise RegistryVersionError(
                f"Non-sequential registry version: "
                f"{self.table}/{record_id}; "
                f"expected {expected_version}, "
                f"received {version}"
            )

        payload = json.dumps(
            validated.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )

        self.connection.execute(
            f"""
            INSERT INTO {self.table} (
                {self.identifier},
                record_version,
                record_sha256,
                record_json
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                record_id,
                version,
                digest,
                payload,
            ),
        )

        return True


class RegistryStore:
    """Access point for the independent SA-DTAG registries."""

    def __init__(
        self,
        connection: sqlite3.Connection,
    ):
        self.sources = _VersionedRegistry(
            connection,
            SourceRecord,
            "source_records",
            "source_id",
        )

        self.evidence = _VersionedRegistry(
            connection,
            EvidenceRecord,
            "evidence_records",
            "evidence_id",
        )

        self.verification = _VersionedRegistry(
            connection,
            VerificationRecord,
            "verification_records",
            "verification_id",
        )

        self.authorizations = _VersionedRegistry(
            connection,
            AuthorizationRecord,
            "authorization_records",
            "authorization_id",
        )
