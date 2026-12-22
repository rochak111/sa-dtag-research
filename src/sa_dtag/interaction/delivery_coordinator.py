"""Protected simulated outbound recommendation delivery."""

import sqlite3
from datetime import datetime

from pydantic import TypeAdapter

from sa_dtag.governance.context import (
    governance_evaluation_scope,
)

from sa_dtag.governance.decision_factory import (
    construct_governance_decision,
    validate_decision_identity,
)

from sa_dtag.persistence.database import (
    write_transaction,
)

from sa_dtag.persistence.decision_store import (
    GovernanceDecisionStore,
)

from sa_dtag.persistence.execution_store import (
    AuditStore,
    ExecutionStore,
    make_execution_repository,
)

from sa_dtag.persistence.request_store import (
    RequestStore,
)

from sa_dtag.schemas.common import (
    Direction,
    Identifier,
    OutboundDecision,
    UtcTimestamp,
)

from sa_dtag.schemas.governance import (
    ExecutionRecord,
    ExecutionResult,
    ExecutionStatus,
    OutboundDecisionRecord,
    PolicySet,
)

from sa_dtag.schemas.requests import (
    RecommendationCandidate,
    contract_digest,
)


class DeliveryProcessingError(RuntimeError):
    """Protected delivery could not be established."""


def make_delivery_record(
    candidate,
    decision_id,
    delivered_at,
    status,
    reason,
    state_version=None,
):

    fields = {
        "execution_id": "EXEC-DRAFT",
        "direction": Direction.OUTBOUND,
        "request_id": candidate.candidate_id,
        "request_sha256": contract_digest(candidate),
        "patient_id": candidate.patient_id,
        "domain_id": candidate.domain_id,
        "decision_id": decision_id,
        "status": status,
        "executed_at": delivered_at,
        "reason_code": reason,
        "state_version_before": state_version,
        "state_version_after": state_version,
    }

    draft = ExecutionRecord(**fields)

    fields["execution_id"] = (
        f"EXEC-OUT-{contract_digest(draft)}"
    )

    return ExecutionRecord(**fields)


class DeliveryCoordinator:
    """
    Sole protected delivery boundary for simulated recommendations.

    No external notifications or clinical interventions are sent.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        policy_provider,
        configuration_provider,
    ):

        if not all(
            callable(provider)
            for provider in (
                policy_provider,
                configuration_provider,
            )
        ):

            raise TypeError(
                "Policy and configuration providers are mandatory."
            )

        self.connection = connection

        self.policy_provider = policy_provider

        self.configuration_provider = configuration_provider

        self.requests = RequestStore(connection)

        self.decisions = GovernanceDecisionStore(connection)

        self.executions = ExecutionStore(connection)

        self.audits = AuditStore(connection)

        self._repository = make_execution_repository(
            connection
        )

    def _matches_persisted_request(self, candidate):

        persisted = self.requests.candidates.get(
            candidate.candidate_id
        )

        return (
            persisted is not None
            and contract_digest(persisted)
            == contract_digest(candidate)
        )

    def _matches_decision(self, candidate, decision):

        if not isinstance(
            decision,
            OutboundDecisionRecord,
        ):

            return False

        binding = decision.binding

        return (
            binding.request_id == candidate.candidate_id
            and binding.request_sha256
            == contract_digest(candidate)
            and binding.patient_id == candidate.patient_id
            and binding.domain_id == candidate.domain_id
            and binding.source_id == candidate.source_id
            and binding.expected_state_version
            == candidate.expected_state_version
        )

    def _previous_delivery(self, candidate):

        row = self.connection.execute(
            """
            SELECT execution_id
            FROM execution_records
            WHERE direction = 'OUTBOUND'
              AND request_id = ?
              AND status = 'DELIVERED'
            """,
            (candidate.candidate_id,),
        ).fetchone()

        if row is None:
            return None

        return self.executions.get(row[0])

    def _record_outcome(
        self,
        candidate,
        decision_id,
        delivered_at,
        status,
        reason,
        *,
        persisted=True,
        state_version=None,
    ):

        record = make_delivery_record(
            candidate,
            decision_id,
            delivered_at,
            status,
            reason,
            state_version,
        )

        if persisted:

            self.executions.register_in_transaction(
                record
            )

        return ExecutionResult(
            record=record,
            persisted=persisted,
        )

    def _persist_success(
        self,
        candidate,
        decision,
        delivered_at,
        state_version,
    ):

        execution = make_delivery_record(
            candidate,
            decision.decision_id,
            delivered_at,
            ExecutionStatus.DELIVERED,
            "DELIVERY_VALIDATED",
            state_version,
        )

        self.executions._validate_binding(execution)

        inserted = self._repository.append_in_transaction(
            execution
        )

        if not inserted:

            raise DeliveryProcessingError(
                "Unexpected existing delivery record."
            )

        if not self.audits.record_execution_in_transaction(
            execution
        ):

            raise DeliveryProcessingError(
                "Unexpected existing delivery audit."
            )

        if self.executions.get(
            execution.execution_id
        ) != execution:

            raise DeliveryProcessingError(
                "Delivery persistence verification failed."
            )

        return ExecutionResult(
            record=execution,
            persisted=True,
        )

    def _deliver_in_transaction(
        self,
        candidate,
        decision_id,
        delivered_at,
    ):

        if not self._matches_persisted_request(candidate):

            return self._record_outcome(
                candidate,
                None,
                delivered_at,
                ExecutionStatus.BLOCKED,
                "REQUEST_MISSING_OR_MISMATCHED",
                persisted=False,
            )

        decision = (
            self.decisions.get(decision_id)
            if decision_id is not None
            else None
        )

        if not self._matches_decision(candidate, decision):

            return self._record_outcome(
                candidate,
                None,
                delivered_at,
                ExecutionStatus.BLOCKED,
                "DECISION_MISSING_OR_MISMATCHED",
            )

        validate_decision_identity(decision)

        previous = self._previous_delivery(candidate)

        if previous is not None:

            if (
                previous.decision_id == decision_id
                and previous.request_sha256
                == contract_digest(candidate)
                and previous.executed_at <= delivered_at
                and decision.outcome == OutboundDecision.APPROVE
            ):

                return ExecutionResult(
                    record=previous,
                    persisted=True,
                    replayed=True,
                )

            return self._record_outcome(
                candidate,
                decision_id,
                delivered_at,
                ExecutionStatus.BLOCKED,
                "DELIVERY_ALREADY_RECORDED",
            )

        if decision.outcome != OutboundDecision.APPROVE:

            return self._record_outcome(
                candidate,
                decision_id,
                delivered_at,
                ExecutionStatus.BLOCKED,
                "APPROVAL_REQUIRED",
            )

        if (
            decision.valid_until is None
            or delivered_at < decision.evaluated_at
            or delivered_at >= decision.valid_until
        ):

            return self._record_outcome(
                candidate,
                decision_id,
                delivered_at,
                ExecutionStatus.REEVALUATION_REQUIRED,
                "DECISION_NOT_CURRENTLY_VALID",
            )

        binding = decision.binding

        policy = self.policy_provider(
            binding.variant,
            candidate.domain_id,
        )

        if (
            not isinstance(policy, PolicySet)
            or policy.variant != binding.variant
            or contract_digest(policy)
            != binding.policy_set_sha256
        ):

            return self._record_outcome(
                candidate,
                decision_id,
                delivered_at,
                ExecutionStatus.REEVALUATION_REQUIRED,
                "ACTIVE_POLICY_CHANGED",
            )

        configuration = self.configuration_provider(
            candidate.domain_id
        )

        with governance_evaluation_scope(
            self.connection,
            candidate,
            policy,
            configuration,
            delivered_at,
        ) as context:

            if (
                context.state is None
                or context.state.state_version
                != candidate.expected_state_version
            ):

                return self._record_outcome(
                    candidate,
                    decision_id,
                    delivered_at,
                    ExecutionStatus.REEVALUATION_REQUIRED,
                    "CURRENT_STATE_VERSION_CHANGED",
                )

            fresh = construct_governance_decision(
                context
            )

            if (
                not isinstance(fresh, OutboundDecisionRecord)
                or fresh.outcome != OutboundDecision.APPROVE
                or fresh.binding != decision.binding
                or fresh.evaluated_at != delivered_at
                or fresh.valid_until is None
                or fresh.valid_until <= delivered_at
            ):

                return self._record_outcome(
                    candidate,
                    decision_id,
                    delivered_at,
                    ExecutionStatus.REEVALUATION_REQUIRED,
                    "CURRENT_GOVERNANCE_CHANGED",
                )

            return self._persist_success(
                candidate,
                decision,
                delivered_at,
                context.state.state_version,
            )

    def deliver(
        self,
        candidate: RecommendationCandidate,
        decision_id: str | None,
        delivered_at: datetime,
    ) -> ExecutionResult:

        if self.connection.in_transaction:

            raise DeliveryProcessingError(
                "Delivery requires transaction ownership."
            )

        if not isinstance(
            candidate,
            RecommendationCandidate,
        ):

            raise TypeError(
                "A recommendation candidate is required."
            )

        candidate = RecommendationCandidate.model_validate(
            candidate.model_dump(mode="json")
        )

        delivered_at = TypeAdapter(
            UtcTimestamp
        ).validate_python(delivered_at)

        if decision_id is not None:

            decision_id = TypeAdapter(
                Identifier
            ).validate_python(decision_id)

        try:

            with write_transaction(self.connection):

                return self._deliver_in_transaction(
                    candidate,
                    decision_id,
                    delivered_at,
                )

        except Exception:

            # The original protected transaction is rolled back.
            # Attempt to record a non-authorizing failure.

            failure = make_delivery_record(
                candidate,
                None,
                delivered_at,
                ExecutionStatus.DELIVERY_FAILED,
                "DELIVERY_PROCESSING_FAILURE",
            )

            try:

                with write_transaction(self.connection):

                    if not self._matches_persisted_request(
                        candidate
                    ):

                        return ExecutionResult(
                            record=failure,
                            persisted=False,
                        )

                    self.executions.register_in_transaction(
                        failure
                    )

                return ExecutionResult(
                    record=failure,
                    persisted=True,
                )

            except Exception:

                return ExecutionResult(
                    record=failure,
                    persisted=False,
                )
