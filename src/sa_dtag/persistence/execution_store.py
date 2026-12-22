"""Execution outcome and structured audit persistence."""

import hashlib
import sqlite3

from sa_dtag.persistence.database import (
    TransactionError,
    write_transaction,
)

from sa_dtag.persistence.decision_store import (
    GovernanceDecisionStore,
)

from sa_dtag.persistence.records import (
    RecordIntegrityError,
    RecordPersistenceError,
    _ImmutableRecordRepository,
)

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.schemas.audit import (
    AuditCategory,
    AuditRecord,
    ExecutionAuditDetails,
)

from sa_dtag.schemas.common import Direction

from sa_dtag.schemas.governance import (
    ExecutionRecord,
    ExecutionStatus,
    GovernanceProcessingFailure,
)

from sa_dtag.schemas.requests import contract_digest


class ExecutionBindingError(RecordPersistenceError):

    """Execution does not match its request or decision."""


class ProtectedExecutionError(RecordPersistenceError):

    """Successful execution requires protected coordination."""


SUCCESSFUL_STATUSES = frozenset({
    ExecutionStatus.DELIVERED,
    ExecutionStatus.COMMITTED,
})


def execution_metadata(record):

    return {
        "execution_id": record.execution_id,
        "direction": Direction(record.direction).value,
        "request_id": record.request_id,
        "patient_id": record.patient_id,
        "domain_id": record.domain_id,
        "decision_id": record.decision_id,
        "status": ExecutionStatus(record.status).value,
        "request_sha256": record.request_sha256,
        "record_sha256": contract_digest(record),
    }


def audit_metadata(record):

    return {
        "audit_id": record.audit_id,
        "category": record.category.value,
        "direction": (
            Direction(record.direction).value
            if record.direction is not None
            else None
        ),
        "request_id": record.request_id,
        "decision_id": record.decision_id,
        "execution_id": record.execution_id,
        "occurred_at": record.occurred_at.isoformat(),
    }


def make_execution_repository(connection):

    return _ImmutableRecordRepository(
        connection=connection,
        schema=ExecutionRecord,
        record_types=(ExecutionRecord,),
        table="execution_records",
        key_columns=("execution_id",),
        payload_column="record_json",
        metadata_for=execution_metadata,
    )


def execution_audit_id(execution_id: str) -> str:

    digest = hashlib.sha256(
        execution_id.encode("utf-8")
    ).hexdigest()

    return f"AUD-EXEC-{digest}"


def build_execution_audit(
    execution: ExecutionRecord,
) -> AuditRecord:

    return AuditRecord(
        audit_id=execution_audit_id(
            execution.execution_id
        ),
        category=AuditCategory.EXECUTION_OUTCOME,
        direction=execution.direction,
        request_id=execution.request_id,
        decision_id=execution.decision_id,
        execution_id=execution.execution_id,
        occurred_at=execution.executed_at,
        details=ExecutionAuditDetails(
            request_sha256=execution.request_sha256,
            status=execution.status,
            reason_code=execution.reason_code,
            state_version_before=(
                execution.state_version_before
            ),
            state_version_after=(
                execution.state_version_after
            ),
        ),
    )


class AuditStore:

    def __init__(
        self,
        connection: sqlite3.Connection,
    ):

        self.connection = connection

        self._executions = make_execution_repository(
            connection
        )

        self._audits = _ImmutableRecordRepository(
            connection=connection,
            schema=AuditRecord,
            record_types=(AuditRecord,),
            table="audit_records",
            key_columns=("audit_id",),
            payload_column="details_json",
            metadata_for=audit_metadata,
        )

    def get(self, audit_id: str):

        audit = self._audits.get(audit_id)

        if audit is None:
            return None

        if audit.category == AuditCategory.EXECUTION_OUTCOME:

            execution = self._executions.get(
                audit.execution_id
            )

            if execution is None:
                raise RecordIntegrityError(
                    "Audit references missing execution"
                )

            expected = build_execution_audit(
                execution
            )

            if audit != expected:
                raise RecordIntegrityError(
                    "Execution audit content mismatch"
                )

        return audit

    def count(self) -> int:

        return self._audits.count()

    def record_execution_in_transaction(
        self,
        execution: ExecutionRecord,
    ) -> bool:

        if not self.connection.in_transaction:
            raise TransactionError(
                "An active transaction is required"
            )

        persisted = self._executions.get(
            execution.execution_id
        )

        if persisted != execution:

            raise RecordIntegrityError(
                "Execution audit requires the exact "
                "persisted execution record"
            )

        audit = build_execution_audit(execution)

        return self._audits.append_in_transaction(
            audit
        )

    def record_processing_failure(
        self,
        audit_id: str,
        failure: GovernanceProcessingFailure,
    ) -> bool:

        with write_transaction(self.connection):

            return self.record_processing_failure_in_transaction(
                audit_id,
                failure,
            )

    def record_processing_failure_in_transaction(
        self,
        audit_id: str,
        failure: GovernanceProcessingFailure,
    ) -> bool:

        if not self.connection.in_transaction:
            raise TransactionError(
                "An active transaction is required"
            )

        validated = (
            GovernanceProcessingFailure.model_validate(
                failure.model_dump(mode="json")
            )
        )

        audit = AuditRecord(
            audit_id=audit_id,
            category=AuditCategory.PROCESSING_FAILURE,
            direction=validated.direction,
            request_id=validated.request_id,
            occurred_at=validated.occurred_at,
            details=validated,
        )

        return self._audits.append_in_transaction(
            audit
        )


class ExecutionStore:
    """
    Persistence for execution records.

    At this implementation stage, only non-successful
    execution outcomes may be registered through this API.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
    ):

        self.connection = connection

        self.requests = RequestStore(connection)

        self.decisions = GovernanceDecisionStore(
            connection
        )

        self.audits = AuditStore(connection)

        self._executions = make_execution_repository(
            connection
        )

    def _validate_binding(
        self,
        execution: ExecutionRecord,
    ):

        direction = Direction(execution.direction)

        if direction == Direction.OUTBOUND:

            request = self.requests.candidates.get(
                execution.request_id
            )

        else:

            request = self.requests.transitions.get(
                execution.request_id
            )

        if request is None:
            raise ExecutionBindingError(
                "Referenced execution request not found"
            )

        if (
            contract_digest(request)
            != execution.request_sha256
        ):
            raise ExecutionBindingError(
                "Execution request digest mismatch"
            )

        if (
            request.patient_id != execution.patient_id
            or request.domain_id != execution.domain_id
        ):
            raise ExecutionBindingError(
                "Execution request context mismatch"
            )

        if execution.decision_id is not None:

            decision = self.decisions.get(
                execution.decision_id
            )

            if decision is None:
                raise ExecutionBindingError(
                    "Referenced execution decision not found"
                )

            binding = decision.binding

            if (
                Direction(binding.direction) != direction
                or binding.request_id != execution.request_id
                or binding.request_sha256 != execution.request_sha256
                or binding.patient_id != execution.patient_id
                or binding.domain_id != execution.domain_id
            ):
                raise ExecutionBindingError(
                    "Execution decision binding mismatch"
                )

    def _require_audit(self, execution):

        expected = build_execution_audit(
            execution
        )

        actual = self.audits.get(
            expected.audit_id
        )

        if actual != expected:
            raise RecordIntegrityError(
                "Execution audit missing or inconsistent"
            )

    def register(
        self,
        execution: ExecutionRecord,
    ) -> bool:

        with write_transaction(self.connection):

            return self.register_in_transaction(
                execution
            )

    def register_in_transaction(
        self,
        execution: ExecutionRecord,
    ) -> bool:

        if not self.connection.in_transaction:
            raise TransactionError(
                "An active transaction is required"
            )

        validated = self._executions.validate_input(
            execution
        )

        if validated.status in SUCCESSFUL_STATUSES:

            raise ProtectedExecutionError(
                "Successful outcomes require the protected "
                "execution coordinator"
            )

        self._validate_binding(validated)

        inserted = self._executions.append_in_transaction(
            validated
        )

        if inserted:

            audit_inserted = (
                self.audits.record_execution_in_transaction(
                    validated
                )
            )

            if not audit_inserted:
                raise RecordIntegrityError(
                    "Unexpected existing execution audit"
                )

        else:

            self._require_audit(validated)

        return inserted

    def get(self, execution_id: str):

        execution = self._executions.get(
            execution_id
        )

        if execution is None:
            return None

        self._validate_binding(execution)

        self._require_audit(execution)

        return execution

    def count(self) -> int:

        return self._executions.count()
