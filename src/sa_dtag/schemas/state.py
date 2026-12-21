"""Digital twin state contracts for the SA-DTAG research prototype."""

from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, StrictBool, model_validator

from sa_dtag.schemas.common import (
    BaseContract,
    Identifier,
    StateVersion,
    UtcTimestamp,
)


NonNegativeInteger = Annotated[
    int,
    Field(strict=True, ge=0),
]


class ProfileState(BaseContract):
    """Synthetic patient identity and engagement preferences."""

    patient_id: Identifier
    domain_id: Identifier
    participation_enabled: StrictBool = True

    preferred_activity_ids: tuple[Identifier, ...] = ()
    opted_out_activity_ids: tuple[Identifier, ...] = ()

    @model_validator(mode="after")
    def validate_preferences(self) -> Self:

        if len(set(self.preferred_activity_ids)) != len(
            self.preferred_activity_ids
        ):
            raise ValueError("Duplicate preferred activity identifiers.")

        if len(set(self.opted_out_activity_ids)) != len(
            self.opted_out_activity_ids
        ):
            raise ValueError("Duplicate opted-out activity identifiers.")

        if set(self.preferred_activity_ids) & set(
            self.opted_out_activity_ids
        ):
            raise ValueError(
                "An activity cannot be preferred and opted out simultaneously."
            )

        return self


class ParticipationKind(StrEnum):
    COMPLETION = "COMPLETION"
    SELF_REPORTED_COMPLETION = "SELF_REPORTED_COMPLETION"


class EngagementRecord(BaseContract):
    """A behavioral participation record."""

    event_id: Identifier
    source_id: Identifier
    activity_id: Identifier
    participation_kind: ParticipationKind
    recorded_at: UtcTimestamp


class EngagementState(BaseContract):
    """Behavioral and gamification-related state only."""

    completed_activities: NonNegativeInteger = 0
    engagement_points: NonNegativeInteger = 0

    participation_history: tuple[EngagementRecord, ...] = ()


class AdmissionOrigin(StrEnum):
    INITIAL_FIXTURE = "INITIAL_FIXTURE"
    GOVERNED_TRANSITION = "GOVERNED_TRANSITION"


class AuthorizedReference(BaseContract):
    """Common provenance for an authorized clinical-relevant reference."""

    authorization_id: Identifier
    origin: AdmissionOrigin
    decision_id: Identifier | None = None

    @model_validator(mode="after")
    def validate_admission_origin(self) -> Self:

        if (
            self.origin == AdmissionOrigin.GOVERNED_TRANSITION
            and self.decision_id is None
        ):
            raise ValueError(
                "A governed transition requires a decision reference."
            )

        if (
            self.origin == AdmissionOrigin.INITIAL_FIXTURE
            and self.decision_id is not None
        ):
            raise ValueError(
                "Initial fixtures must not contain fabricated decision references."
            )

        return self


class ClinicalObservationReference(AuthorizedReference):
    """Reference to an authorized, externally established observation."""

    observation_id: Identifier
    event_id: Identifier
    source_id: Identifier
    evidence_id: Identifier
    verification_id: Identifier
    observed_at: UtcTimestamp


class PermissionStatus(StrEnum):
    ACTIVE = "ACTIVE"
    REVOKED = "REVOKED"


class ActivityPermissionReference(AuthorizedReference):
    """A stored reference to an activity-specific permission."""

    permission_id: Identifier
    activity_id: Identifier
    status: PermissionStatus


class ClinicalRestrictionReference(AuthorizedReference):
    """A reference to an externally established restriction."""

    restriction_id: Identifier


class ClinicalRelevantState(BaseContract):
    """Restricted healthcare-related references.

    Raw reports and quarantined feedback do not belong in this state.
    """

    observations: tuple[ClinicalObservationReference, ...] = ()
    permissions: tuple[ActivityPermissionReference, ...] = ()
    restrictions: tuple[ClinicalRestrictionReference, ...] = ()

    @model_validator(mode="after")
    def validate_unique_references(self) -> Self:

        observation_ids = [
            item.observation_id for item in self.observations
        ]

        permission_ids = [
            item.permission_id for item in self.permissions
        ]

        restriction_ids = [
            item.restriction_id for item in self.restrictions
        ]

        if len(observation_ids) != len(set(observation_ids)):
            raise ValueError("Duplicate observation references.")

        if len(permission_ids) != len(set(permission_ids)):
            raise ValueError("Duplicate permission references.")

        if len(restriction_ids) != len(set(restriction_ids)):
            raise ValueError("Duplicate restriction references.")

        return self


class DigitalTwinState(BaseContract):
    """Versioned digital patient-state representation."""

    profile: ProfileState
    engagement: EngagementState
    clinical_relevant: ClinicalRelevantState

    state_version: StateVersion = 1
    updated_at: UtcTimestamp

    last_transition_id: Identifier | None = None

    @property
    def patient_id(self) -> str:
        return self.profile.patient_id

    @property
    def domain_id(self) -> str:
        return self.profile.domain_id

    @model_validator(mode="after")
    def validate_state_metadata(self) -> Self:

        if self.state_version == 1 and self.last_transition_id is not None:
            raise ValueError(
                "Initial state must not contain a committed transition identifier."
            )

        if self.state_version > 1 and self.last_transition_id is None:
            raise ValueError(
                "An updated state requires a transition identifier."
            )

        return self
