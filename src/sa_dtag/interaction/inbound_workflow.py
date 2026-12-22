"""End-to-end orchestration of governed synthetic feedback."""

import sqlite3

from dataclasses import dataclass
from datetime import datetime

from pydantic import TypeAdapter

from sa_dtag.governance.context import (
    governance_evaluation_scope,
)

from sa_dtag.governance.decision_factory import (
    construct_governance_decision,
)

from sa_dtag.governance.decision_service import (
    DecisionRegistrationResult,
    DecisionRegistrationStatus,
    GovernanceDecisionService,
)

from sa_dtag.ingestion.feedback_ingestion import (
    FeedbackIngestionResult,
    FeedbackIngestionService,
)

from sa_dtag.persistence.commit_coordinator import (
    CommitCoordinator,
    CommitPreconditionError,
    CommitValidationContext,
)

from sa_dtag.persistence.execution_store import (
    ExecutionStore,
)

from sa_dtag.persistence.state_store import (
    StateVersionConflictError,
)

from sa_dtag.schemas.common import (
    Direction,
    InboundDecision,
    UtcTimestamp,
)

from sa_dtag.schemas.governance import (
    ExecutionRecord,
    ExecutionResult,
    ExecutionStatus,
    ExperimentalVariant,
    InboundDecisionRecord,
)

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    StateTransition,
    contract_digest,
)


class InboundWorkflowError(RuntimeError):
    """Inbound workflow could not be safely completed."""


@dataclass(frozen=True, slots=True)
class InboundWorkflowResult:

    ingestion: FeedbackIngestionResult

    registration: DecisionRegistrationResult | None = None

    execution: ExecutionResult | None = None

    @property
    def transition(self):

        return self.ingestion.transition

    @property
    def decision(self):

        return (
            self.registration.decision
            if self.registration is not None
            else None
        )


class InboundWorkflowService:
    """
    Connect the existing inbound architectural components.

    This service cannot independently authorize or commit
    protected digital twin state.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        policy_provider,
        configuration_provider,
    ):

        self.connection = connection

        self.ingestion = FeedbackIngestionService(
            connection,
            configuration_provider,
        )

        self.governance = GovernanceDecisionService(
            connection,
            policy_provider,
            configuration_provider,
        )

        self.executions = ExecutionStore(connection)

        self.coordinator = CommitCoordinator(
            connection,
            policy_provider,
            configuration_provider,
            self._revalidate,
        )

    def _revalidate(
        self,
        context: CommitValidationContext,
    ) -> InboundDecisionRecord:
        """
        Reevaluate the actual persisted transition inside
        the protected commit transaction.

        No additional decision is registered here.
        """

        with governance_evaluation_scope(
            self.connection,
            context.transition,
            context.policy_set,
            context.configuration,
            context.applied_at,
        ) as evaluation:

            fresh = construct_governance_decision(
                evaluation
            )

        if not isinstance(
            fresh,
            InboundDecisionRecord,
        ):

            raise InboundWorkflowError(
                "Inbound revalidation returned an invalid decision."
            )

        return fresh

    def _record_noncommit(
        self,
        transition: StateTransition,
        decision_id: str,
        applied_at: datetime,
        status: ExecutionStatus,
        reason_code: str,
    ) -> ExecutionResult:

        if status not in {
            ExecutionStatus.BLOCKED,
            ExecutionStatus.REEVALUATION_REQUIRED,
            ExecutionStatus.COMMIT_FAILED,
        }:

            raise InboundWorkflowError(
                "Non-commit recording cannot establish success."
            )

        fields = {
            "execution_id": "EXEC-DRAFT",

            "direction": Direction.INBOUND,

            "request_id": transition.transition_id,

            "request_sha256": contract_digest(transition),

            "patient_id": transition.patient_id,

            "domain_id": transition.domain_id,

            "decision_id": decision_id,

            "status": status,

            "executed_at": applied_at,

            "reason_code": reason_code,
        }

        draft = ExecutionRecord(**fields)

        fields["execution_id"] = (
            f"EXEC-IN-{contract_digest(draft)}"
        )

        record = ExecutionRecord(**fields)

        # ExecutionStore persists the non-successful
        # execution and its audit in one transaction.

        self.executions.register(record)

        return ExecutionResult(
            record=record,
            persisted=True,
            replayed=False,
        )

    def run(
        self,
        event: FeedbackEvent,
        variant: ExperimentalVariant,
        evaluated_at: datetime,
        applied_at: datetime | None = None,
    ) -> InboundWorkflowResult:

        if self.connection.in_transaction:

            raise InboundWorkflowError(
                "Workflow requires transaction ownership."
            )

        if not isinstance(
            variant,
            ExperimentalVariant,
        ):

            raise InboundWorkflowError(
                "Unsupported experimental variant."
            )

        adapter = TypeAdapter(UtcTimestamp)

        evaluated_at = adapter.validate_python(
            evaluated_at
        )

        applied_at = adapter.validate_python(
            applied_at
            if applied_at is not None
            else evaluated_at
        )

        if applied_at < evaluated_at:

            raise InboundWorkflowError(
                "Execution cannot precede evaluation."
            )

        ingestion = self.ingestion.ingest(
            event,
            evaluated_at,
        )

        transition = ingestion.transition

        if transition is None:

            if ingestion.failure is None:

                raise InboundWorkflowError(
                    "Ingestion returned neither proposal nor failure."
                )

            return InboundWorkflowResult(
                ingestion=ingestion,
            )

        registration = (
            self.governance.generate_and_register(
                transition,
                variant,
                evaluated_at,
            )
        )

        if (
            registration.status
            == DecisionRegistrationStatus.COMMITTED_REPLAY
        ):

            replay = registration.committed_replay

            if (
                replay is None
                or replay.committed_transition is None
            ):

                raise InboundWorkflowError(
                    "Committed replay lacks historical context."
                )

            execution = self.coordinator.commit(
                transition,
                ingestion.event,
                replay.committed_transition.decision_id,
                applied_at,
            )

            return InboundWorkflowResult(
                ingestion=ingestion,
                registration=registration,
                execution=execution,
            )

        decision = registration.decision

        if not isinstance(
            decision,
            InboundDecisionRecord,
        ):

            raise InboundWorkflowError(
                "No registered inbound decision available."
            )

        if (
            decision.outcome
            != InboundDecision.AUTHORIZE_UPDATE
        ):

            execution = self._record_noncommit(
                transition,
                decision.decision_id,
                applied_at,
                ExecutionStatus.BLOCKED,
                f"INBOUND_{decision.outcome.value}",
            )

        else:

            try:

                execution = self.coordinator.commit(
                    transition,
                    ingestion.event,
                    decision.decision_id,
                    applied_at,
                )

            except (
                CommitPreconditionError,
                StateVersionConflictError,
            ):

                execution = self._record_noncommit(
                    transition,
                    decision.decision_id,
                    applied_at,
                    ExecutionStatus.REEVALUATION_REQUIRED,
                    "INBOUND_REVALIDATION_REQUIRED",
                )

            except Exception as processing_error:

                try:

                    execution = self._record_noncommit(
                        transition,
                        decision.decision_id,
                        applied_at,
                        ExecutionStatus.COMMIT_FAILED,
                        "INBOUND_COMMIT_FAILURE",
                    )

                except Exception as audit_error:

                    processing_error.add_note(
                        "The non-successful execution could "
                        "not be persisted."
                    )

                    raise processing_error from audit_error

        return InboundWorkflowResult(
            ingestion=ingestion,
            registration=registration,
            execution=execution,
        )
