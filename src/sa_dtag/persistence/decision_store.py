"""Persistence and exact request binding for governance decisions."""

import sqlite3

from sa_dtag.governance.bindings import (
    RequestBindingError,
    build_request_binding_fields,
)

from sa_dtag.persistence.database import (
    TransactionError,
    write_transaction,
)

from sa_dtag.persistence.records import (
    RecordPersistenceError,
    _ImmutableRecordRepository,
)

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.schemas.common import Direction

from sa_dtag.schemas.governance import (
    GovernanceDecision,
    InboundDecisionRecord,
    OutboundDecisionRecord,
    RegistryKind,
)

from sa_dtag.schemas.requests import contract_digest


class DecisionBindingError(RecordPersistenceError):
    """A governance decision fails its persistence binding checks."""


def decision_metadata(record):

    binding = record.binding

    return {
        "decision_id": record.decision_id,
        "direction": Direction(record.direction).value,
        "request_id": binding.request_id,
        "patient_id": binding.patient_id,
        "domain_id": binding.domain_id,
        "outcome": record.outcome.value,
        "request_sha256": binding.request_sha256,
        "record_sha256": contract_digest(record),
    }


class GovernanceDecisionStore:
    """
    Persist governance decisions bound to existing requests.

    Registration is not execution authorization. Current policy,
    state, authority and decision validity must be rechecked
    before any protected operation.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
    ):

        self.connection = connection

        self.requests = RequestStore(connection)

        self.registries = RegistryStore(connection)

        self._decisions = _ImmutableRecordRepository(
            connection=connection,
            schema=GovernanceDecision,
            record_types=(
                OutboundDecisionRecord,
                InboundDecisionRecord,
            ),
            table="governance_decisions",
            key_columns=("decision_id",),
            payload_column="record_json",
            metadata_for=decision_metadata,
        )

    def _validate_request_binding(self, decision):

        binding = decision.binding

        if binding.direction == Direction.OUTBOUND:

            request = self.requests.candidates.get(
                binding.request_id
            )

            if request is None:
                raise DecisionBindingError(
                    "Referenced recommendation candidate not found"
                )

            event = None

        elif binding.direction == Direction.INBOUND:

            request = self.requests.transitions.get(
                binding.request_id
            )

            if request is None:
                raise DecisionBindingError(
                    "Referenced state transition not found"
                )

            event = self.requests.feedback.get(
                request.source_id,
                request.event_id,
            )

            if event is None:
                raise DecisionBindingError(
                    "Referenced feedback event not found"
                )

        else:
            raise DecisionBindingError(
                "Unsupported decision direction"
            )

        try:

            expected_fields = build_request_binding_fields(
                request,
                event,
            )

        except RequestBindingError as exc:

            raise DecisionBindingError(
                str(exc)
            ) from exc

        for field, expected in expected_fields.items():

            if getattr(binding, field) != expected:

                raise DecisionBindingError(
                    f"Exact request binding mismatch: {field}"
                )

    def _validate_registry_bindings(self, decision):
        """
        Verify that historical registry references actually exist.

        Current-record status is intentionally not evaluated here.
        """

        repositories = {
            RegistryKind.SOURCE: self.registries.sources,
            RegistryKind.EVIDENCE: self.registries.evidence,
            RegistryKind.VERIFICATION: self.registries.verification,
            RegistryKind.AUTHORIZATION: self.registries.authorizations,
        }

        for reference in decision.binding.registry_bindings:

            repository = repositories[reference.registry]

            record = repository.get_version(
                reference.record_id,
                reference.record_version,
            )

            if record is None:
                raise DecisionBindingError(
                    f"Referenced registry version not found: "
                    f"{reference.record_id}"
                )

            if (
                contract_digest(record)
                != reference.record_sha256
            ):
                raise DecisionBindingError(
                    f"Registry binding digest mismatch: "
                    f"{reference.record_id}"
                )

    def _validate_binding(self, decision):

        self._validate_request_binding(decision)

        self._validate_registry_bindings(decision)

    def register(self, decision) -> bool:

        with write_transaction(self.connection):

            return self.register_in_transaction(
                decision
            )

    def register_in_transaction(self, decision) -> bool:

        if not self.connection.in_transaction:
            raise TransactionError(
                "An active transaction is required"
            )

        validated = self._decisions.validate_input(
            decision
        )

        self._validate_binding(validated)

        return self._decisions.append_in_transaction(
            validated
        )

    def get(self, decision_id: str):

        decision = self._decisions.get(
            decision_id
        )

        if decision is None:
            return None

        self._validate_binding(decision)

        return decision

    def count(self) -> int:

        return self._decisions.count()
