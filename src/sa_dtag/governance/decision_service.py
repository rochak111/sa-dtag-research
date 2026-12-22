"""Transactional generation and registration of governance decisions."""

from __future__ import annotations

import sqlite3

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pydantic import TypeAdapter

from sa_dtag.governance.context import (
    GovernanceContextError,
    GovernanceRequest,
    governance_evaluation_scope,
)

from sa_dtag.governance.decision_factory import (
    DecisionRecord,
    construct_governance_decision,
    validate_decision_identity,
)

from sa_dtag.governance.processing_failure import (
    DecisionFailureAuditError,
    RegistrationProgress,
    persist_processing_failure,
)

from sa_dtag.persistence.commit_store import (
    CommittedTransitionStore,
    IdempotencyResult,
)

from sa_dtag.persistence.database import write_transaction

from sa_dtag.persistence.decision_store import GovernanceDecisionStore

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.schemas.common import UtcTimestamp

from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    FailureStage,
    PolicySet,
)

from sa_dtag.schemas.requests import (
    RecommendationCandidate,
    StateTransition,
    contract_digest,
)


class DecisionRegistrationError(RuntimeError):
    """A governance decision could not be safely registered."""


class DecisionRegistrationStatus(StrEnum):

    REGISTERED = "REGISTERED"

    ALREADY_REGISTERED = "ALREADY_REGISTERED"

    COMMITTED_REPLAY = "COMMITTED_REPLAY"


@dataclass(frozen=True, slots=True)
class DecisionRegistrationResult:

    status: DecisionRegistrationStatus

    decision: DecisionRecord | None = None

    committed_replay: IdempotencyResult | None = None

    @property
    def inserted(self) -> bool:

        return (
            self.status
            == DecisionRegistrationStatus.REGISTERED
        )


class GovernanceDecisionService:
    """
    Construct and persist governance decisions transactionally.

    Requests must already be persisted.

    Neither decision registration nor replay resolution
    independently executes a protected operation.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        policy_provider,
        configuration_provider,
    ):

        if not callable(policy_provider):

            raise DecisionRegistrationError(
                "A controlled policy provider is required."
            )

        if not callable(configuration_provider):

            raise DecisionRegistrationError(
                "A controlled configuration provider is required."
            )

        self.connection = connection

        self.policy_provider = policy_provider

        self.configuration_provider = configuration_provider

        self.decisions = GovernanceDecisionStore(
            connection
        )

        self.requests = RequestStore(
            connection
        )

        self.committed = CommittedTransitionStore(
            connection
        )

    def _resolve_committed_replay(
        self,
        request: GovernanceRequest,
        variant: ExperimentalVariant,
    ) -> DecisionRegistrationResult | None:
        """
        Resolve exact committed inbound replays before
        requesting a new active policy configuration.
        """

        if not isinstance(
            request,
            StateTransition,
        ):

            return None

        persisted = self.requests.transitions.get(
            request.transition_id
        )

        if persisted is None:

            raise GovernanceContextError(
                "The governance request has not been persisted."
            )

        if (
            contract_digest(persisted)

            != contract_digest(request)
        ):

            raise GovernanceContextError(
                "Supplied request differs from the persisted request."
            )

        event = self.requests.feedback.get(
            persisted.source_id,
            persisted.event_id,
        )

        if event is None:

            raise GovernanceContextError(
                "The inbound request has no persisted feedback event."
            )

        replay = self.committed.resolve(
            persisted,
            event,
        )

        if replay.status.value != "EXACT_REPLAY":

            # Other idempotency statuses remain subject
            # to ordinary governance evaluation.

            return None

        committed_transition = replay.committed_transition

        if committed_transition is None:

            raise DecisionRegistrationError(
                "Committed replay lacks its historical record."
            )

        historical = self.decisions.get(
            committed_transition.decision_id
        )

        if historical is None:

            raise DecisionRegistrationError(
                "Committed replay lacks its historical decision."
            )

        validate_decision_identity(
            historical
        )

        if historical.binding.variant != variant:

            raise DecisionRegistrationError(
                "Committed transition belongs to a different "
                "experimental variant."
            )

        # Do not return a historical decision as a new
        # executable authorization.

        return DecisionRegistrationResult(
            status=(
                DecisionRegistrationStatus.COMMITTED_REPLAY
            ),

            decision=None,

            committed_replay=replay,
        )

    def generate_and_register(
        self,
        request: GovernanceRequest,
        variant: ExperimentalVariant,
        evaluated_at: datetime,
    ) -> DecisionRegistrationResult:
        """Own the complete registration transaction."""

        if self.connection.in_transaction:

            raise DecisionRegistrationError(
                "Use the caller-owned transaction interface."
            )

        progress = RegistrationProgress()

        try:

            with write_transaction(
                self.connection
            ):

                return self._generate_and_register_in_transaction(
                    request,
                    variant,
                    evaluated_at,
                    progress,
                )

        except Exception as processing_error:

            try:

                audit_id = persist_processing_failure(
                    self.connection,
                    request,
                    variant,
                    evaluated_at,
                    progress.stage,
                    processing_error,
                )

            except Exception as audit_error:

                raise DecisionFailureAuditError(
                    processing_error,
                    audit_error,
                ) from processing_error

            processing_error.add_note(
                f"Processing failure audit recorded: {audit_id}"
            )

            raise

    def generate_and_register_in_transaction(
        self,
        request: GovernanceRequest,
        variant: ExperimentalVariant,
        evaluated_at: datetime,
    ) -> DecisionRegistrationResult:
        """
        Generate a decision inside a caller-owned transaction.

        The caller remains responsible for its final commit
        or rollback.
        """

        return self._generate_and_register_in_transaction(
            request,
            variant,
            evaluated_at,
            RegistrationProgress(),
        )

    def _generate_and_register_in_transaction(
        self,
        request: GovernanceRequest,
        variant: ExperimentalVariant,
        evaluated_at: datetime,
        progress: RegistrationProgress,
    ) -> DecisionRegistrationResult:

        progress.stage = FailureStage.INGESTION

        if not self.connection.in_transaction:

            raise DecisionRegistrationError(
                "An active transaction is required."
            )

        if not isinstance(
            request,
            (
                RecommendationCandidate,
                StateTransition,
            ),
        ):

            raise DecisionRegistrationError(
                "Unsupported governance request."
            )

        if not isinstance(
            variant,
            ExperimentalVariant,
        ):

            raise DecisionRegistrationError(
                "Unsupported experimental variant."
            )

        evaluated_at = TypeAdapter(
            UtcTimestamp
        ).validate_python(
            evaluated_at
        )

        replay = self._resolve_committed_replay(
            request,
            variant,
        )

        if replay is not None:

            return replay

        progress.stage = FailureStage.POLICY_RESOLUTION

        policy_set = self.policy_provider(
            variant,
            request.domain_id,
        )

        if (
            not isinstance(policy_set, PolicySet)

            or policy_set.variant != variant
        ):

            raise DecisionRegistrationError(
                "Policy provider returned an invalid "
                "or mismatched variant."
            )

        configuration = self.configuration_provider(
            request.domain_id
        )

        progress.stage = FailureStage.INGESTION

        with governance_evaluation_scope(
            self.connection,
            request,
            policy_set,
            configuration,
            evaluated_at,
        ) as context:

            progress.stage = FailureStage.GOVERNANCE_EVALUATION

            decision = construct_governance_decision(
                context
            )

            validate_decision_identity(
                decision
            )

            progress.stage = FailureStage.DECISION_PERSISTENCE

            inserted = self.decisions.register_in_transaction(
                decision
            )

            persisted = self.decisions.get(
                decision.decision_id
            )

            if (
                persisted is None

                or persisted != decision
            ):

                raise DecisionRegistrationError(
                    "Registered decision verification failed."
                )

            validate_decision_identity(
                persisted
            )

            status = (
                DecisionRegistrationStatus.REGISTERED

                if inserted

                else DecisionRegistrationStatus.ALREADY_REGISTERED
            )

            return DecisionRegistrationResult(
                status=status,

                decision=persisted,
            )
