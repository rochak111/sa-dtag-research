"""Deterministic closed-loop simulation for the synthetic PoC."""

import sqlite3

from typing import Annotated, Literal

from pydantic import Field, model_validator

from sa_dtag.governance.decision_service import (
    DecisionRegistrationStatus,
)

from sa_dtag.interaction.inbound_workflow import (
    InboundWorkflowService,
)

from sa_dtag.interaction.outbound_workflow import (
    OutboundWorkflowService,
)

from sa_dtag.persistence.state_store import (
    DigitalTwinStateStore,
)

from sa_dtag.schemas.authority import SHA256Digest

from sa_dtag.schemas.common import (
    BaseContract,
    Identifier,
    UtcTimestamp,
)

from sa_dtag.schemas.governance import (
    ExecutionResult,
    ExperimentalVariant,
    GovernanceProcessingFailure,
    InboundDecisionRecord,
    OutboundDecisionRecord,
)

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    RecommendationCandidate,
    StateTransition,
    contract_digest,
)

from sa_dtag.schemas.state import DigitalTwinState


class SimulationError(RuntimeError):
    """The simulation cannot safely proceed."""


class OutboundSimulationStep(BaseContract):

    step_id: Identifier

    kind: Literal["OUTBOUND"] = "OUTBOUND"

    at: UtcTimestamp

    source_id: Identifier

    authorization_references: dict[
        Identifier,
        Identifier,
    ] = Field(default_factory=dict)


class InboundSimulationStep(BaseContract):

    step_id: Identifier

    kind: Literal["INBOUND"] = "INBOUND"

    at: UtcTimestamp

    event: FeedbackEvent


SimulationStep = Annotated[
    OutboundSimulationStep | InboundSimulationStep,
    Field(discriminator="kind"),
]


class SimulationPlan(BaseContract):
    """
    A predefined external event sequence.

    The experimental variant is deliberately excluded.
    Both variants can receive an identical plan.
    """

    scenario_id: Identifier

    patient_id: Identifier

    domain_id: Identifier

    initial_state_sha256: SHA256Digest

    steps: Annotated[
        tuple[SimulationStep, ...],
        Field(min_length=1),
    ]

    @model_validator(mode="after")
    def validate_sequence(self):

        identities = [
            step.step_id
            for step in self.steps
        ]

        if len(identities) != len(set(identities)):

            raise ValueError(
                "Duplicate simulation step identifiers."
            )

        previous = None

        for step in self.steps:

            if (
                previous is not None
                and step.at < previous
            ):

                raise ValueError(
                    "Simulation steps must follow chronological order."
                )

            if isinstance(
                step,
                InboundSimulationStep,
            ):

                event = step.event

                if (
                    event.patient_id != self.patient_id
                    or event.domain_id != self.domain_id
                ):

                    raise ValueError(
                        "Feedback context differs from the simulation plan."
                    )

                if event.received_at > step.at:

                    raise ValueError(
                        "Feedback cannot be processed before reception."
                    )

            previous = step.at

        return self


class SimulationStepTrace(BaseContract):
    """Observed results of one formative simulation step."""

    step_id: Identifier

    kind: Literal["OUTBOUND", "INBOUND"]

    at: UtcTimestamp

    state_before: DigitalTwinState

    state_after: DigitalTwinState

    candidate: RecommendationCandidate | None = None

    event: FeedbackEvent | None = None

    transition: StateTransition | None = None

    registration_status: (
        DecisionRegistrationStatus | None
    ) = None

    decision: (
        OutboundDecisionRecord
        | InboundDecisionRecord
        | None
    ) = None

    execution: ExecutionResult | None = None

    processing_failure: (
        GovernanceProcessingFailure | None
    ) = None

    failure_audit_id: Identifier | None = None


class SimulationRunResult(BaseContract):
    """Complete deterministic formative simulation trace."""

    plan: SimulationPlan

    plan_sha256: SHA256Digest

    variant: ExperimentalVariant

    initial_state: DigitalTwinState

    final_state: DigitalTwinState

    steps: tuple[SimulationStepTrace, ...]


class ClosedLoopSimulator:
    """
    Sequential execution of a predefined synthetic simulation.

    A dedicated initialized database is required for each run.
    No protected operation is executed independently of the
    existing workflow services.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        policy_provider,
        configuration_provider,
    ):

        self.connection = connection

        self.states = DigitalTwinStateStore(
            connection
        )

        self.outbound = OutboundWorkflowService(
            connection,
            policy_provider,
            configuration_provider,
        )

        self.inbound = InboundWorkflowService(
            connection,
            policy_provider,
            configuration_provider,
        )

    def _current(
        self,
        plan: SimulationPlan,
    ) -> DigitalTwinState:

        state = self.states.get_current(
            plan.patient_id,
            plan.domain_id,
        )

        if state is None:

            raise SimulationError(
                "Simulation digital twin does not exist."
            )

        return state

    def _require_fresh_database(self):

        tables = (
            "recommendation_candidates",
            "feedback_events",
            "state_transition_requests",
            "governance_decisions",
            "execution_records",
            "committed_transitions",
            "audit_records",
        )

        for table in tables:

            exists = self.connection.execute(
                f"SELECT EXISTS(SELECT 1 FROM {table})"
            ).fetchone()[0]

            if exists:

                raise SimulationError(
                    "Simulation requires a dedicated "
                    f"unused workflow database: {table}"
                )

    def run(
        self,
        plan: SimulationPlan,
        variant: ExperimentalVariant,
    ) -> SimulationRunResult:

        if self.connection.in_transaction:

            raise SimulationError(
                "Simulation requires transaction ownership."
            )

        if not isinstance(
            variant,
            ExperimentalVariant,
        ):

            raise SimulationError(
                "Unsupported experimental variant."
            )

        if not isinstance(
            plan,
            SimulationPlan,
        ):

            raise TypeError(
                "A validated simulation plan is required."
            )

        plan = SimulationPlan.model_validate(
            plan.model_dump(mode="json")
        )

        self._require_fresh_database()

        initial = self._current(plan)

        if (
            contract_digest(initial)
            != plan.initial_state_sha256
        ):

            raise SimulationError(
                "Initial digital twin digest mismatch."
            )

        if plan.steps[0].at < initial.updated_at:

            raise SimulationError(
                "Simulation begins before the initial snapshot."
            )

        traces = []

        for step in plan.steps:

            before = self._current(plan)

            if isinstance(
                step,
                OutboundSimulationStep,
            ):

                result = self.outbound.run(
                    patient_id=plan.patient_id,
                    domain_id=plan.domain_id,
                    source_id=step.source_id,
                    variant=variant,
                    evaluated_at=step.at,
                    delivered_at=step.at,
                    authorization_references=(
                        step.authorization_references
                    ),
                )

                trace = SimulationStepTrace(
                    step_id=step.step_id,
                    kind=step.kind,
                    at=step.at,
                    state_before=before,
                    state_after=self._current(plan),
                    candidate=result.candidate,
                    registration_status=(
                        result.registration.status
                        if result.registration is not None
                        else None
                    ),
                    decision=result.decision,
                    execution=result.execution,
                )

            else:

                result = self.inbound.run(
                    step.event,
                    variant,
                    evaluated_at=step.at,
                    applied_at=step.at,
                )

                trace = SimulationStepTrace(
                    step_id=step.step_id,
                    kind=step.kind,
                    at=step.at,
                    state_before=before,
                    state_after=self._current(plan),
                    event=result.ingestion.event,
                    transition=result.transition,
                    registration_status=(
                        result.registration.status
                        if result.registration is not None
                        else None
                    ),
                    decision=result.decision,
                    execution=result.execution,
                    processing_failure=(
                        result.ingestion.failure
                    ),
                    failure_audit_id=(
                        result.ingestion.failure_audit_id
                    ),
                )

            traces.append(trace)

        return SimulationRunResult(
            plan=plan,
            plan_sha256=contract_digest(plan),
            variant=variant,
            initial_state=initial,
            final_state=self._current(plan),
            steps=tuple(traces),
        )
