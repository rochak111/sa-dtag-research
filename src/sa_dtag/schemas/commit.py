"""Committed transition and idempotency contracts."""

from enum import Enum

from pydantic import model_validator

from sa_dtag.schemas.common import (
    BaseContract,
    Identifier,
    StateVersion,
    UtcTimestamp,
)

from sa_dtag.schemas.authority import SHA256Digest


class CommittedTransitionRecord(BaseContract):

    transition_id: Identifier

    source_id: Identifier

    event_id: Identifier

    patient_id: Identifier

    domain_id: Identifier

    decision_id: Identifier

    execution_id: Identifier

    state_version_before: StateVersion

    state_version_after: StateVersion

    event_content_sha256: SHA256Digest

    transition_sha256: SHA256Digest

    committed_at: UtcTimestamp

    @model_validator(mode="after")
    def validate_version_progression(self):

        if (
            self.state_version_after
            != self.state_version_before + 1
        ):
            raise ValueError(
                "Committed state version must increase by one"
            )

        return self


class IdempotencyStatus(str, Enum):

    NEW = "NEW"

    EXACT_REPLAY = "EXACT_REPLAY"

    TRANSITION_CONFLICT = "TRANSITION_CONFLICT"

    EVENT_CONTENT_CONFLICT = "EVENT_CONTENT_CONFLICT"

    EVENT_ALREADY_COMMITTED = "EVENT_ALREADY_COMMITTED"


class IdempotencyResult(BaseContract):

    status: IdempotencyStatus

    committed_transition: (
        CommittedTransitionRecord | None
    ) = None

    @model_validator(mode="after")
    def validate_committed_reference(self):

        if self.status == IdempotencyStatus.NEW:

            if self.committed_transition is not None:
                raise ValueError(
                    "New requests cannot claim committed transitions"
                )

        elif self.committed_transition is None:

            raise ValueError(
                "Existing-operation classifications require "
                "a committed transition reference"
            )

        return self
