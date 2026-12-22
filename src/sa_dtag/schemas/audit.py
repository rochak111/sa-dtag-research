"""Structured architectural audit records for SA-DTAG."""

from enum import Enum

from pydantic import model_validator

from sa_dtag.schemas.common import (
    BaseContract,
    Direction,
    Identifier,
    StateVersion,
    UtcTimestamp,
)

from sa_dtag.schemas.authority import SHA256Digest

from sa_dtag.schemas.governance import (
    ExecutionStatus,
    GovernanceProcessingFailure,
)


class AuditCategory(str, Enum):

    EXECUTION_OUTCOME = "EXECUTION_OUTCOME"

    PROCESSING_FAILURE = "PROCESSING_FAILURE"


class ExecutionAuditDetails(BaseContract):

    request_sha256: SHA256Digest

    status: ExecutionStatus

    reason_code: Identifier

    state_version_before: StateVersion | None = None

    state_version_after: StateVersion | None = None


class AuditRecord(BaseContract):

    audit_id: Identifier

    category: AuditCategory

    direction: Direction | None = None

    request_id: Identifier | None = None

    decision_id: Identifier | None = None

    execution_id: Identifier | None = None

    occurred_at: UtcTimestamp

    details: (
        ExecutionAuditDetails
        | GovernanceProcessingFailure
    )

    @model_validator(mode="after")
    def validate_audit_context(self):

        if self.category == AuditCategory.EXECUTION_OUTCOME:

            if not isinstance(
                self.details,
                ExecutionAuditDetails,
            ):
                raise ValueError(
                    "Execution audit requires execution details"
                )

            if (
                self.direction is None
                or self.request_id is None
                or self.execution_id is None
            ):
                raise ValueError(
                    "Execution audit requires execution context"
                )

        elif self.category == AuditCategory.PROCESSING_FAILURE:

            if not isinstance(
                self.details,
                GovernanceProcessingFailure,
            ):
                raise ValueError(
                    "Processing failure audit requires failure details"
                )

            if (
                self.decision_id is not None
                or self.execution_id is not None
            ):
                raise ValueError(
                    "Early processing failures cannot claim "
                    "registered decisions or executions"
                )

            if (
                self.direction != self.details.direction
                or self.request_id != self.details.request_id
                or self.occurred_at != self.details.occurred_at
            ):
                raise ValueError(
                    "Processing failure audit context mismatch"
                )

        return self
