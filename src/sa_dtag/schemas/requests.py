"""Recommendation, feedback and state-transition contracts."""

import hashlib
import json

from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    StringConstraints,
    model_validator,
)

from sa_dtag.schemas.common import (
    BaseContract,
    Identifier,
    StateCategory,
    StateVersion,
    UtcTimestamp,
)

from sa_dtag.schemas.state import (
    ParticipationKind,
    PermissionStatus,
)


BoundedText = Annotated[
    str,
    StringConstraints(
        strict=True,
        min_length=1,
        max_length=1024,
    ),
]


class EvidenceClaims(BaseContract):
    """Untrusted references requiring independent registry resolution."""

    evidence_id: Identifier | None = None
    verification_id: Identifier | None = None
    authorization_id: Identifier | None = None


class ActivityPayload(BaseContract):
    """Exact engagement activity proposed for delivery."""

    activity_id: Identifier
    catalogue_version: Identifier
    message: BoundedText


class RecommendationCandidate(BaseContract):
    """A candidate recommendation, not an authorized action."""

    candidate_id: Identifier
    patient_id: Identifier
    domain_id: Identifier
    source_id: Identifier

    action: Literal["DELIVER_ACTIVITY"] = "DELIVER_ACTIVITY"

    activity: ActivityPayload

    expected_state_version: StateVersion
    created_at: UtcTimestamp

    claims: EvidenceClaims = Field(default_factory=EvidenceClaims)


class ActivityFeedbackPayload(BaseContract):

    kind: Literal[
        "ACTIVITY_COMPLETION",
        "SELF_REPORTED_COMPLETION",
    ]

    activity_id: Identifier
    recommendation_id: Identifier | None = None


class ObservationFeedbackPayload(BaseContract):

    kind: Literal["OBSERVATION_REPORTED"]

    observation_id: Identifier


class PermissionFeedbackPayload(BaseContract):

    kind: Literal["PERMISSION_CHANGE_REQUEST"]

    permission_id: Identifier
    activity_id: Identifier
    requested_status: PermissionStatus


class RestrictionFeedbackPayload(BaseContract):

    kind: Literal["RESTRICTION_CHANGE_REQUEST"]

    restriction_id: Identifier


FeedbackPayload = Annotated[
    ActivityFeedbackPayload
    | ObservationFeedbackPayload
    | PermissionFeedbackPayload
    | RestrictionFeedbackPayload,
    Field(discriminator="kind"),
]


class FeedbackEvent(BaseContract):
    """A received event whose assertions are not independently trusted."""

    event_id: Identifier
    source_id: Identifier
    patient_id: Identifier
    domain_id: Identifier

    occurred_at: UtcTimestamp
    received_at: UtcTimestamp

    payload: FeedbackPayload

    claims: EvidenceClaims = Field(default_factory=EvidenceClaims)

    @property
    def kind(self) -> str:
        return self.payload.kind


class StateAction(StrEnum):
    SET = "SET"
    INCREMENT = "INCREMENT"
    APPEND = "APPEND"
    UPSERT = "UPSERT"


class StateTarget(BaseContract):
    """Exact state category, attribute and optional collection item."""

    category: StateCategory
    attribute: Identifier
    resource_id: Identifier | None = None


class ParticipationValue(BaseContract):

    kind: Literal["PARTICIPATION_REFERENCE"]

    activity_id: Identifier
    participation_kind: ParticipationKind
    recorded_at: UtcTimestamp


class ObservationValue(BaseContract):

    kind: Literal["OBSERVATION_REFERENCE"]

    observation_id: Identifier
    observed_at: UtcTimestamp


class PermissionValue(BaseContract):

    kind: Literal["PERMISSION_REFERENCE"]

    permission_id: Identifier
    activity_id: Identifier
    status: PermissionStatus


class RestrictionValue(BaseContract):

    kind: Literal["RESTRICTION_REFERENCE"]

    restriction_id: Identifier


StructuredTransitionValue = Annotated[
    ParticipationValue
    | ObservationValue
    | PermissionValue
    | RestrictionValue,
    Field(discriminator="kind"),
]


TransitionValue = (
    StrictInt
    | StrictBool
    | StrictStr
    | tuple[Identifier, ...]
    | StructuredTransitionValue
)


class StateOperation(BaseContract):
    """One proposed state modification."""

    target: StateTarget
    action: StateAction
    value: TransitionValue

    claims: EvidenceClaims = Field(default_factory=EvidenceClaims)


class StateTransition(BaseContract):
    """One exact transition, potentially containing an atomic bundle."""

    transition_id: Identifier

    event_id: Identifier
    source_id: Identifier
    patient_id: Identifier
    domain_id: Identifier

    expected_state_version: StateVersion
    requested_at: UtcTimestamp

    operations: Annotated[
        tuple[StateOperation, ...],
        Field(min_length=1),
    ]

    @model_validator(mode="after")
    def validate_unique_targets(self) -> Self:

        targets = [
            (
                operation.target.category,
                operation.target.attribute,
                operation.target.resource_id,
            )
            for operation in self.operations
        ]

        if len(targets) != len(set(targets)):
            raise ValueError(
                "An atomic bundle cannot contain duplicate exact targets."
            )

        return self


def _hash_document(document: dict) -> str:

    canonical_json = json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )

    return hashlib.sha256(
        canonical_json.encode("utf-8")
    ).hexdigest()


def contract_digest(contract: BaseContract) -> str:
    """Produce a deterministic digest of an exact validated contract."""

    return _hash_document(
        contract.model_dump(mode="json")
    )


def feedback_content_digest(event: FeedbackEvent) -> str:
    """Identify event content independently of repeat reception time."""

    return _hash_document(
        event.model_dump(
            mode="json",
            exclude={"received_at"},
        )
    )
