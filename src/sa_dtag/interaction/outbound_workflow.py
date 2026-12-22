"""End-to-end orchestration of simulated outbound recommendations."""

import sqlite3

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from sa_dtag.gamification.candidate_generation import (
    CandidateGenerationService,
)

from sa_dtag.governance.decision_service import (
    DecisionRegistrationResult,
    GovernanceDecisionService,
)

from sa_dtag.interaction.delivery_coordinator import (
    DeliveryCoordinator,
)

from sa_dtag.personalization.knowledge_based import (
    PersonalizationContext,
)

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.schemas.governance import (
    ExecutionResult,
    ExperimentalVariant,
)

from sa_dtag.schemas.requests import (
    RecommendationCandidate,
)


class OutboundWorkflowError(RuntimeError):
    """Outbound workflow could not be completed."""


@dataclass(frozen=True, slots=True)
class OutboundWorkflowResult:

    candidate: RecommendationCandidate | None = None

    registration: DecisionRegistrationResult | None = None

    execution: ExecutionResult | None = None

    @property
    def decision(self):

        return (
            self.registration.decision
            if self.registration is not None
            else None
        )


class OutboundWorkflowService:
    """
    Connect existing outbound architectural components.

    Orchestration provides no independent execution authority.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        policy_provider,
        configuration_provider,
    ):

        self.connection = connection

        self.configuration_provider = configuration_provider

        self.states = DigitalTwinStateStore(connection)

        self.requests = RequestStore(connection)

        self.candidates = CandidateGenerationService()

        self.governance = GovernanceDecisionService(
            connection,
            policy_provider,
            configuration_provider,
        )

        self.delivery = DeliveryCoordinator(
            connection,
            policy_provider,
            configuration_provider,
        )

    def run(
        self,
        *,
        patient_id: str,
        domain_id: str,
        source_id: str,
        variant: ExperimentalVariant,
        evaluated_at: datetime,
        delivered_at: datetime | None = None,
        authorization_references: (
            Mapping[str, str] | None
        ) = None,
    ) -> OutboundWorkflowResult:

        if self.connection.in_transaction:

            raise OutboundWorkflowError(
                "Workflow requires transaction ownership."
            )

        state = self.states.get_current(
            patient_id,
            domain_id,
        )

        if state is None:

            raise OutboundWorkflowError(
                "Current digital twin state is unavailable."
            )

        configuration = self.configuration_provider(
            domain_id
        )

        context = PersonalizationContext.from_state(
            state
        )

        candidate = self.candidates.generate(
            context,
            configuration,
            source_id=source_id,
            created_at=evaluated_at,
            authorization_references=authorization_references,
        )

        if candidate is None:

            return OutboundWorkflowResult()

        self.requests.candidates.append(
            candidate
        )

        registration = self.governance.generate_and_register(
            candidate,
            variant,
            evaluated_at,
        )

        if registration.decision is None:

            raise OutboundWorkflowError(
                "No outbound governance decision returned."
            )

        execution = self.delivery.deliver(
            candidate,
            registration.decision.decision_id,
            delivered_at
            if delivered_at is not None
            else evaluated_at,
        )

        return OutboundWorkflowResult(
            candidate=candidate,
            registration=registration,
            execution=execution,
        )
