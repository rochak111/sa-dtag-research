"""Model-independent, knowledge-based activity selection."""

from collections import Counter
from typing import Protocol

from pydantic import StrictBool, model_validator

from sa_dtag.schemas.common import (
    BaseContract,
    Identifier,
    StateVersion,
)

from sa_dtag.schemas.domain import (
    ActivityDefinition,
    LoadedDomainConfiguration,
)

from sa_dtag.schemas.state import DigitalTwinState


class PersonalizationContextError(ValueError):
    """Invalid personalization context."""


class PersonalizationContext(BaseContract):
    """
    Permitted state projection for engagement personalization.

    Clinical observations, permissions, restrictions and raw
    feedback are not exposed through this interface.
    """

    patient_id: Identifier
    domain_id: Identifier
    state_version: StateVersion

    participation_enabled: StrictBool

    preferred_activity_ids: tuple[Identifier, ...] = ()
    opted_out_activity_ids: tuple[Identifier, ...] = ()

    previous_activity_ids: tuple[Identifier, ...] = ()

    @model_validator(mode="after")
    def validate_preferences(self):

        preferred = set(self.preferred_activity_ids)
        opted_out = set(self.opted_out_activity_ids)

        if preferred.intersection(opted_out):
            raise ValueError(
                "Conflicting participation preferences."
            )

        return self

    @classmethod
    def from_state(
        cls,
        state: DigitalTwinState,
    ) -> "PersonalizationContext":

        return cls(
            patient_id=state.profile.patient_id,
            domain_id=state.profile.domain_id,
            state_version=state.state_version,
            participation_enabled=(
                state.profile.participation_enabled
            ),
            preferred_activity_ids=tuple(
                state.profile.preferred_activity_ids
            ),
            opted_out_activity_ids=tuple(
                state.profile.opted_out_activity_ids
            ),
            previous_activity_ids=tuple(
                item.activity_id
                for item in
                state.engagement.participation_history
            ),
        )


class PersonalizationAdapter(Protocol):
    """Replaceable activity-ranking interface."""

    def rank(
        self,
        context: PersonalizationContext,
        configuration: LoadedDomainConfiguration,
        *,
        referenced_activity_ids: tuple[str, ...] = (),
    ) -> tuple[ActivityDefinition, ...]:
        ...


class KnowledgeBasedPersonalizer:
    """
    Deterministic engagement activity ranking.

    Ranking does not constitute governance approval.
    """

    def rank(
        self,
        context: PersonalizationContext,
        configuration: LoadedDomainConfiguration,
        *,
        referenced_activity_ids: tuple[str, ...] = (),
    ) -> tuple[ActivityDefinition, ...]:

        domain = configuration.domain

        if context.domain_id != domain.domain_id:
            raise PersonalizationContextError(
                "Personalization domain mismatch."
            )

        if not domain.synthetic_only:
            raise PersonalizationContextError(
                "Only synthetic contexts are supported."
            )

        if not context.participation_enabled:
            return ()

        preferred = set(context.preferred_activity_ids)

        opted_out = set(context.opted_out_activity_ids)

        referenced = set(referenced_activity_ids)

        participation_counts = Counter(
            context.previous_activity_ids
        )

        eligible = []

        for activity in domain.activities:

            activity_id = activity.activity_id

            if activity_id in opted_out:
                continue

            if (
                activity.requires_authorization
                and activity_id not in referenced
            ):
                continue

            eligible.append(activity)

        def ranking_key(activity):

            return (
                participation_counts[activity.activity_id],
                0 if activity.activity_id in preferred else 1,
                activity.selection_rank,
                activity.activity_id,
            )

        return tuple(
            sorted(
                eligible,
                key=ranking_key,
            )
        )
