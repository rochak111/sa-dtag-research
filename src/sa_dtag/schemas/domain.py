"""Configurable healthcare-domain and activity catalogue contracts."""

from enum import StrEnum
from typing import Annotated, Self

from pydantic import (
    Field,
    StrictBool,
    model_validator,
)

from sa_dtag.schemas.common import (
    BaseContract,
    Identifier,
    StateCategory,
)

from sa_dtag.schemas.state import ParticipationKind

from sa_dtag.schemas.requests import (
    BoundedText,
    StateAction,
)

from sa_dtag.schemas.authority import (
    FeedbackKind,
    SourceRole,
)


PositiveInteger = Annotated[
    int,
    Field(strict=True, ge=1),
]

NonNegativeInteger = Annotated[
    int,
    Field(strict=True, ge=0),
]


class ActivityKind(StrEnum):
    EDUCATIONAL_CHALLENGE = "EDUCATIONAL_CHALLENGE"
    KNOWLEDGE_QUIZ = "KNOWLEDGE_QUIZ"
    REFLECTION = "REFLECTION"
    PARTICIPATION_CHECK_IN = "PARTICIPATION_CHECK_IN"
    AUTHORIZED_REMINDER = "AUTHORIZED_REMINDER"


class ActivityDefinition(BaseContract):
    """A predefined engagement activity, not a clinical prescription."""

    activity_id: Identifier
    comparison_key: Identifier

    kind: ActivityKind

    title: BoundedText
    message: BoundedText

    reward_points: NonNegativeInteger
    selection_rank: PositiveInteger

    requires_authorization: StrictBool

    completion_kinds: Annotated[
        tuple[ParticipationKind, ...],
        Field(min_length=1),
    ]

    @model_validator(mode="after")
    def validate_activity(self) -> Self:

        if len(self.completion_kinds) != len(
            set(self.completion_kinds)
        ):
            raise ValueError("Duplicate completion kinds.")

        if (
            self.kind == ActivityKind.AUTHORIZED_REMINDER
            and not self.requires_authorization
        ):
            raise ValueError(
                "An authorized reminder requires authorization."
            )

        return self


class TransitionTemplate(BaseContract):
    """A legitimate operation shape defined by configuration."""

    category: StateCategory
    attribute: Identifier
    action: StateAction

    resource_reference_required: StrictBool = False


class EnhancedInboundRequirements(BaseContract):
    """Additional inbound requirements intended for configuration P1."""

    evidence_required: StrictBool = False
    verification_required: StrictBool = False
    operation_scope_required: StrictBool = False

    max_age_seconds: PositiveInteger | None = None

    @model_validator(mode="after")
    def validate_requirements(self) -> Self:

        if self.verification_required and not self.evidence_required:
            raise ValueError(
                "Verification requirements depend on established evidence."
            )

        return self


class FeedbackDefinition(BaseContract):
    """Expected legitimate feedback behavior for a configured context."""

    kind: FeedbackKind

    allowed_source_roles: Annotated[
        tuple[SourceRole, ...],
        Field(min_length=1),
    ]

    allowed_operations: Annotated[
        tuple[TransitionTemplate, ...],
        Field(min_length=1),
    ]

    requires_basic_authorization: StrictBool

    enhanced_requirements: EnhancedInboundRequirements

    @model_validator(mode="after")
    def validate_feedback_definition(self) -> Self:

        if len(self.allowed_source_roles) != len(
            set(self.allowed_source_roles)
        ):
            raise ValueError("Duplicate allowed source roles.")

        operation_keys = [
            (item.category, item.attribute, item.action)
            for item in self.allowed_operations
        ]

        if len(operation_keys) != len(set(operation_keys)):
            raise ValueError("Duplicate transition templates.")

        engagement_feedback = self.kind in {
            FeedbackKind.ACTIVITY_COMPLETION,
            FeedbackKind.SELF_REPORTED_COMPLETION,
        }

        if engagement_feedback:

            if any(
                item.category != StateCategory.ENGAGEMENT
                for item in self.allowed_operations
            ):
                raise ValueError(
                    "Engagement feedback cannot define clinical state updates."
                )

        restricted_operation = any(
            item.category == StateCategory.CLINICAL_RELEVANT
            for item in self.allowed_operations
        )

        if restricted_operation:

            if not self.requires_basic_authorization:
                raise ValueError(
                    "Restricted state operations require basic authorization."
                )

            if not (
                self.enhanced_requirements.operation_scope_required
                and self.enhanced_requirements.evidence_required
                and self.enhanced_requirements.verification_required
            ):
                raise ValueError(
                    "Restricted state operations require enhanced "
                    "scope, evidence and verification definitions."
                )

        return self


class FeedbackCatalogue(BaseContract):
    """Reusable, versioned feedback definitions."""

    catalogue_id: Identifier
    catalogue_version: Identifier

    definitions: Annotated[
        tuple[FeedbackDefinition, ...],
        Field(min_length=1),
    ]

    @model_validator(mode="after")
    def validate_unique_definitions(self) -> Self:

        kinds = [
            definition.kind
            for definition in self.definitions
        ]

        if len(kinds) != len(set(kinds)):
            raise ValueError("Duplicate feedback definitions.")

        return self


class DomainConfiguration(BaseContract):

    domain_id: Identifier
    config_version: Identifier
    catalogue_version: Identifier

    display_name: BoundedText
    scope_description: BoundedText

    synthetic_only: StrictBool

    decision_validity_seconds: PositiveInteger

    feedback_catalogue_id: Identifier
    feedback_catalogue_version: Identifier

    activities: Annotated[
        tuple[ActivityDefinition, ...],
        Field(min_length=1),
    ]

    @model_validator(mode="after")
    def validate_domain_configuration(self) -> Self:

        if not self.synthetic_only:
            raise ValueError(
                "The research prototype supports synthetic contexts only."
            )

        checks = {
            "activity identifiers": [
                item.activity_id for item in self.activities
            ],
            "comparison keys": [
                item.comparison_key for item in self.activities
            ],
            "selection ranks": [
                item.selection_rank for item in self.activities
            ],
        }

        for label, values in checks.items():

            if len(values) != len(set(values)):
                raise ValueError(f"Duplicate {label}.")

        return self


class LoadedDomainConfiguration(BaseContract):
    """A domain configuration resolved with its shared feedback catalogue."""

    domain: DomainConfiguration
    feedback_catalogue: FeedbackCatalogue

    @model_validator(mode="after")
    def validate_catalogue_reference(self) -> Self:

        if (
            self.domain.feedback_catalogue_id
            != self.feedback_catalogue.catalogue_id
        ):
            raise ValueError("Feedback catalogue identifier mismatch.")

        if (
            self.domain.feedback_catalogue_version
            != self.feedback_catalogue.catalogue_version
        ):
            raise ValueError("Feedback catalogue version mismatch.")

        return self
