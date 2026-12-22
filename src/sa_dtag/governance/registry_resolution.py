"""Independent, evaluation-scoped resolution of registry records."""

from __future__ import annotations

import sqlite3

from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import Iterator

from pydantic import TypeAdapter

from sa_dtag.schemas.common import Identifier

from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    EvidenceRecord,
    SourceRecord,
    VerificationRecord,
)

from sa_dtag.schemas.governance import (
    RegistryBinding,
    RegistryKind,
)

from sa_dtag.schemas.requests import contract_digest

from sa_dtag.persistence.registries import RegistryStore


RegistryRecord = (
    SourceRecord
    | EvidenceRecord
    | VerificationRecord
    | AuthorizationRecord
)


class RegistryResolutionError(RuntimeError):
    """Registry resolution could not be safely completed."""


class ResolutionStatus(StrEnum):

    FOUND = "FOUND"
    NOT_FOUND = "NOT_FOUND"
    ABSENT_REFERENCE = "ABSENT_REFERENCE"


@dataclass(frozen=True, slots=True)
class RegistryResolution:
    """Result of an independent registry lookup."""

    registry: RegistryKind

    record_id: str | None

    status: ResolutionStatus

    record: RegistryRecord | None = None

    binding: RegistryBinding | None = None


_REGISTRY_DEFINITIONS = {
    RegistryKind.SOURCE: (
        "sources",
        SourceRecord,
        "source_id",
    ),
    RegistryKind.EVIDENCE: (
        "evidence",
        EvidenceRecord,
        "evidence_id",
    ),
    RegistryKind.VERIFICATION: (
        "verification",
        VerificationRecord,
        "verification_id",
    ),
    RegistryKind.AUTHORIZATION: (
        "authorizations",
        AuthorizationRecord,
        "authorization_id",
    ),
}


_IDENTIFIER_ADAPTER = TypeAdapter(Identifier)


class RegistryResolver:
    """
    Resolve registry records within one governance evaluation.

    A resolver must not be reused across independent evaluations
    or database transactions.

    Successful resolution establishes record identity, version
    and content integrity. It does not establish authorization
    or clinical validity.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
    ) -> None:

        if not connection.in_transaction:
            raise RegistryResolutionError(
                "Registry resolution requires an active transaction."
            )

        self._connection = connection

        self._store = RegistryStore(connection)

        self._closed = False

        self._cache: dict[
            tuple[RegistryKind, str],
            RegistryResolution,
        ] = {}

    def _require_active_scope(self) -> None:

        if self._closed:
            raise RegistryResolutionError(
                "Registry resolution scope has been closed."
            )

        if not self._connection.in_transaction:
            raise RegistryResolutionError(
                "Registry resolution requires an active transaction."
            )

    def close(self) -> None:

        self._cache.clear()

        self._closed = True

    def resolve(
        self,
        registry: RegistryKind,
        record_id: str | None,
    ) -> RegistryResolution:

        self._require_active_scope()

        if not isinstance(registry, RegistryKind):
            raise RegistryResolutionError(
                "Unsupported registry kind."
            )

        if record_id is None:

            return RegistryResolution(
                registry=registry,
                record_id=None,
                status=ResolutionStatus.ABSENT_REFERENCE,
            )

        record_id = _IDENTIFIER_ADAPTER.validate_python(
            record_id
        )

        key = (registry, record_id)

        cached = self._cache.get(key)

        if cached is not None:
            return cached

        repository_name, record_type, identity_field = (
            _REGISTRY_DEFINITIONS[registry]
        )

        repository = getattr(
            self._store,
            repository_name,
        )

        # Integrity and persistence exceptions must propagate.
        # They must never be converted into successful resolutions.

        record = repository.get_latest(record_id)

        if record is None:

            result = RegistryResolution(
                registry=registry,
                record_id=record_id,
                status=ResolutionStatus.NOT_FOUND,
            )

        else:

            if not isinstance(record, record_type):
                raise RegistryResolutionError(
                    "Registry returned an unexpected record type."
                )

            if getattr(record, identity_field) != record_id:
                raise RegistryResolutionError(
                    "Registry returned a mismatched record identity."
                )

            binding = RegistryBinding(
                registry=registry,
                record_id=record_id,
                record_version=record.record_version,
                record_sha256=contract_digest(record),
            )

            result = RegistryResolution(
                registry=registry,
                record_id=record_id,
                status=ResolutionStatus.FOUND,
                record=record,
                binding=binding,
            )

        self._cache[key] = result

        return result

    def source(
        self,
        source_id: str | None,
    ) -> RegistryResolution:

        return self.resolve(
            RegistryKind.SOURCE,
            source_id,
        )

    def evidence(
        self,
        evidence_id: str | None,
    ) -> RegistryResolution:

        return self.resolve(
            RegistryKind.EVIDENCE,
            evidence_id,
        )

    def verification(
        self,
        verification_id: str | None,
    ) -> RegistryResolution:

        return self.resolve(
            RegistryKind.VERIFICATION,
            verification_id,
        )

    def authorization(
        self,
        authorization_id: str | None,
    ) -> RegistryResolution:

        return self.resolve(
            RegistryKind.AUTHORIZATION,
            authorization_id,
        )

    def bindings(self) -> tuple[RegistryBinding, ...]:
        """Return bindings for records actually resolved."""

        self._require_active_scope()

        bindings = [
            result.binding
            for result in self._cache.values()
            if result.binding is not None
        ]

        return tuple(
            sorted(
                bindings,
                key=lambda binding: (
                    binding.registry.value,
                    binding.record_id,
                ),
            )
        )


@contextmanager
def registry_resolution_scope(
    connection: sqlite3.Connection,
) -> Iterator[RegistryResolver]:
    """
    Supply a resolver for a single evaluation.

    Transaction ownership remains with the calling component.
    """

    resolver = RegistryResolver(connection)

    try:
        yield resolver

    finally:
        resolver.close()
