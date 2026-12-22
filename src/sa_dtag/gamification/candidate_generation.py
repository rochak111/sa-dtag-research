"""Catalogue-based gamification recommendation generation."""

from collections.abc import Mapping
from datetime import datetime

from sa_dtag.personalization.knowledge_based import (
    KnowledgeBasedPersonalizer,
    PersonalizationAdapter,
    PersonalizationContext,
)

from sa_dtag.schemas.domain import (
    LoadedDomainConfiguration,
)

from sa_dtag.schemas.requests import (
    EvidenceClaims,
    RecommendationCandidate,
    contract_digest,
)


class CandidateGenerationError(ValueError):
    """Invalid recommendation generation context."""


def find_catalogue_activity(
    configuration,
    activity_id,
):

    for activity in configuration.domain.activities:

        if activity.activity_id == activity_id:
            return activity

    raise CandidateGenerationError(
        f"Unknown catalogue activity: {activity_id}"
    )


def build_candidate(
    context: PersonalizationContext,
    configuration: LoadedDomainConfiguration,
    *,
    activity_id: str,
    source_id: str,
    created_at: datetime,
    authorization_id: str | None = None,
) -> RecommendationCandidate:
    """
    Construct an exact, deterministic recommendation candidate.

    Candidate creation neither approves nor delivers an activity.
    """

    domain = configuration.domain

    if context.domain_id != domain.domain_id:

        raise CandidateGenerationError(
            "Candidate domain mismatch."
        )

    if not domain.synthetic_only:

        raise CandidateGenerationError(
            "Only synthetic contexts are supported."
        )

    activity = find_catalogue_activity(
        configuration,
        activity_id,
    )

    claims = EvidenceClaims(
        authorization_id=authorization_id,
    )

    fields = {
        "candidate_id": "CAND-PENDING",
        "patient_id": context.patient_id,
        "domain_id": context.domain_id,
        "source_id": source_id,
        "action": "DELIVER_ACTIVITY",
        "expected_state_version": context.state_version,
        "created_at": created_at,
        "activity": {
            "activity_id": activity.activity_id,
            "catalogue_version": domain.catalogue_version,
            "message": activity.message,
        },
        "claims": claims,
    }

    provisional = RecommendationCandidate.model_validate(
        fields
    )

    fields["candidate_id"] = (
        f"CAND-{contract_digest(provisional)}"
    )

    return RecommendationCandidate.model_validate(
        fields
    )


class CandidateGenerationService:
    """
    Shared personalization-to-gamification interface.

    Authorization references are untrusted claims until resolved
    independently by outbound governance.
    """

    def __init__(
        self,
        personalizer: PersonalizationAdapter | None = None,
    ):

        self.personalizer = (
            personalizer
            if personalizer is not None
            else KnowledgeBasedPersonalizer()
        )

    def generate(
        self,
        context: PersonalizationContext,
        configuration: LoadedDomainConfiguration,
        *,
        source_id: str,
        created_at: datetime,
        authorization_references: (
            Mapping[str, str] | None
        ) = None,
    ) -> RecommendationCandidate | None:

        if (
            context.domain_id
            != configuration.domain.domain_id
        ):

            raise CandidateGenerationError(
                "Candidate domain mismatch."
            )

        references = dict(
            authorization_references or {}
        )

        for activity_id, authorization_id in references.items():

            activity = find_catalogue_activity(
                configuration,
                activity_id,
            )

            if not activity.requires_authorization:

                raise CandidateGenerationError(
                    "Authorization reference supplied for "
                    "an unrestricted activity."
                )

            if authorization_id is None:

                raise CandidateGenerationError(
                    "Authorization reference is missing."
                )

            EvidenceClaims(
                authorization_id=authorization_id,
            )

        ranked = self.personalizer.rank(
            context,
            configuration,
            referenced_activity_ids=tuple(
                references.keys()
            ),
        )

        if not ranked:
            return None

        selected_id = ranked[0].activity_id

        return build_candidate(
            context,
            configuration,
            activity_id=selected_id,
            source_id=source_id,
            created_at=created_at,
            authorization_id=references.get(selected_id),
        )
