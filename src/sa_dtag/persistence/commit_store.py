"""Read-only committed transition and idempotency repository."""

import sqlite3

from pydantic import ValidationError

from sa_dtag.persistence.decision_store import (
    GovernanceDecisionStore,
)

from sa_dtag.persistence.execution_store import (
    ExecutionStore,
)

from sa_dtag.persistence.records import RecordIntegrityError

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.persistence.state_store import (
    DigitalTwinStateStore,
)

from sa_dtag.schemas.commit import (
    CommittedTransitionRecord,
    IdempotencyResult,
    IdempotencyStatus,
)

from sa_dtag.schemas.common import (
    Direction,
    InboundDecision,
)

from sa_dtag.schemas.governance import ExecutionStatus

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    StateTransition,
    contract_digest,
    feedback_content_digest,
)


class CommitIntegrityError(RecordIntegrityError):

    """A persisted committed transition is inconsistent."""


class CommitLookupError(ValueError):

    """An incoming event and transition cannot be matched."""


def require(condition, message):

    if not condition:
        raise CommitIntegrityError(message)


class CommittedTransitionStore:

    def __init__(
        self,
        connection: sqlite3.Connection,
    ):

        self.connection = connection

        self.requests = RequestStore(connection)

        self.decisions = GovernanceDecisionStore(
            connection
        )

        self.executions = ExecutionStore(connection)

        self.states = DigitalTwinStateStore(connection)

    def _decode(self, row):

        try:

            record = (
                CommittedTransitionRecord.model_validate(
                    dict(row)
                )
            )

        except ValidationError as exc:

            raise CommitIntegrityError(
                "Committed transition schema validation failed"
            ) from exc

        self._validate_links(record)

        return record

    def _validate_links(
        self,
        record: CommittedTransitionRecord,
    ):

        transition = self.requests.transitions.get(
            record.transition_id
        )

        require(
            transition is not None,
            "Committed transition request missing",
        )

        event = self.requests.feedback.get(
            record.source_id,
            record.event_id,
        )

        require(
            event is not None,
            "Committed feedback event missing",
        )

        require(
            transition.source_id == record.source_id
            and transition.event_id == record.event_id
            and transition.patient_id == record.patient_id
            and transition.domain_id == record.domain_id
            and transition.expected_state_version
            == record.state_version_before,
            "Committed transition context mismatch",
        )

        require(
            event.patient_id == record.patient_id
            and event.domain_id == record.domain_id,
            "Committed event context mismatch",
        )

        require(
            contract_digest(transition)
            == record.transition_sha256,
            "Committed transition digest mismatch",
        )

        require(
            feedback_content_digest(event)
            == record.event_content_sha256,
            "Committed event digest mismatch",
        )

        decision = self.decisions.get(
            record.decision_id
        )

        require(
            decision is not None,
            "Committed governance decision missing",
        )

        require(
            Direction(decision.direction)
            == Direction.INBOUND
            and decision.outcome
            == InboundDecision.AUTHORIZE_UPDATE,
            "Committed transition lacks authorizing decision",
        )

        binding = decision.binding

        require(
            binding.request_id == record.transition_id
            and binding.request_sha256
            == record.transition_sha256
            and binding.event_id == record.event_id
            and binding.event_content_sha256
            == record.event_content_sha256
            and binding.source_id == record.source_id
            and binding.patient_id == record.patient_id
            and binding.domain_id == record.domain_id
            and binding.expected_state_version
            == record.state_version_before,
            "Committed decision binding mismatch",
        )

        require(
            decision.valid_until is not None
            and decision.evaluated_at
            <= record.committed_at
            < decision.valid_until,
            "Commit falls outside decision validity period",
        )

        execution = self.executions.get(
            record.execution_id
        )

        require(
            execution is not None,
            "Committed execution record missing",
        )

        require(
            Direction(execution.direction)
            == Direction.INBOUND
            and execution.status
            == ExecutionStatus.COMMITTED
            and execution.decision_id == record.decision_id
            and execution.request_id == record.transition_id
            and execution.request_sha256
            == record.transition_sha256
            and execution.patient_id == record.patient_id
            and execution.domain_id == record.domain_id
            and execution.state_version_before
            == record.state_version_before
            and execution.state_version_after
            == record.state_version_after
            and execution.executed_at == record.committed_at,
            "Committed execution binding mismatch",
        )

        history = self.states.history(
            record.patient_id,
            record.domain_id,
        )

        require(
            len(history) >= record.state_version_after,
            "Committed state snapshots missing",
        )

        before = history[
            record.state_version_before - 1
        ]

        after = history[
            record.state_version_after - 1
        ]

        require(
            before.updated_at <= record.committed_at,
            "Commit precedes previous state timestamp",
        )

        require(
            after.last_transition_id
            == record.transition_id
            and after.updated_at == record.committed_at,
            "Committed state snapshot binding mismatch",
        )

    def get_by_transition(
        self,
        transition_id: str,
    ):

        row = self.connection.execute(
            """
            SELECT *
            FROM committed_transitions
            WHERE transition_id = ?
            """,
            (transition_id,),
        ).fetchone()

        if row is None:
            return None

        return self._decode(row)

    def get_by_event(
        self,
        source_id: str,
        event_id: str,
    ):

        row = self.connection.execute(
            """
            SELECT *
            FROM committed_transitions
            WHERE source_id = ?
              AND event_id = ?
            """,
            (
                source_id,
                event_id,
            ),
        ).fetchone()

        if row is None:
            return None

        return self._decode(row)

    def count(self) -> int:

        return self.connection.execute(
            "SELECT COUNT(*) FROM committed_transitions"
        ).fetchone()[0]

    def resolve(
        self,
        transition: StateTransition,
        event: FeedbackEvent,
    ) -> IdempotencyResult:
        """
        Classify an incoming operation by historical commit identity.

        During protected execution, this lookup must occur inside
        the same write transaction as the attempted commit.
        """

        transition = StateTransition.model_validate(
            transition.model_dump(mode="json")
        )

        event = FeedbackEvent.model_validate(
            event.model_dump(mode="json")
        )

        if (
            transition.source_id != event.source_id
            or transition.event_id != event.event_id
        ):
            raise CommitLookupError(
                "Transition and feedback event identity mismatch"
            )

        transition_digest = contract_digest(transition)

        event_digest = feedback_content_digest(event)

        existing_transition = self.get_by_transition(
            transition.transition_id
        )

        if existing_transition is not None:

            if (
                existing_transition.transition_sha256
                != transition_digest
            ):

                status = (
                    IdempotencyStatus.TRANSITION_CONFLICT
                )

            elif (
                existing_transition.event_content_sha256
                != event_digest
            ):

                status = (
                    IdempotencyStatus.EVENT_CONTENT_CONFLICT
                )

            else:

                status = IdempotencyStatus.EXACT_REPLAY

            return IdempotencyResult(
                status=status,
                committed_transition=existing_transition,
            )

        existing_event = self.get_by_event(
            event.source_id,
            event.event_id,
        )

        if existing_event is not None:

            if (
                existing_event.event_content_sha256
                != event_digest
            ):

                status = (
                    IdempotencyStatus.EVENT_CONTENT_CONFLICT
                )

            else:

                status = (
                    IdempotencyStatus.EVENT_ALREADY_COMMITTED
                )

            return IdempotencyResult(
                status=status,
                committed_transition=existing_event,
            )

        return IdempotencyResult(
            status=IdempotencyStatus.NEW
        )
