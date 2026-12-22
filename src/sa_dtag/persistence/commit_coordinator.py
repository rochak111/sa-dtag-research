"""Coordinated transactional state updates for SA-DTAG."""

import hashlib
import sqlite3

from dataclasses import dataclass
from datetime import datetime

from pydantic import TypeAdapter

from sa_dtag.digital_twin.state_application import (
    build_next_state,
)

from sa_dtag.persistence.commit_store import (
    CommittedTransitionStore,
)

from sa_dtag.persistence.database import write_transaction

from sa_dtag.persistence.decision_store import (
    GovernanceDecisionStore,
)

from sa_dtag.persistence.execution_store import (
    AuditStore,
    ExecutionStore,
    make_execution_repository,
)

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.persistence.state_store import (
    DigitalTwinStateStore,
)

from sa_dtag.schemas.authority import (
    AuthorizationStatus,
    FeedbackKind,
    SourceCapability,
    SourceRole,
    SourceStatus,
)

from sa_dtag.schemas.commit import (
    CommittedTransitionRecord,
    IdempotencyStatus,
)

from sa_dtag.schemas.common import (
    Direction,
    InboundDecision,
    StateCategory,
    UtcTimestamp,
)

from sa_dtag.schemas.domain import (
    LoadedDomainConfiguration,
)

from sa_dtag.schemas.governance import (
    ExecutionRecord,
    ExecutionResult,
    ExecutionStatus,
    InboundDecisionRecord,
    PolicySet,
    RegistryKind,
)

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    StateTransition,
    contract_digest,
    feedback_content_digest,
)

from sa_dtag.schemas.state import DigitalTwinState


class CommitPreconditionError(RuntimeError):
    """A required protected commit precondition failed."""


class CommitConflictError(CommitPreconditionError):
    """An already processed operation conflicts with the request."""


class CommitRevalidationError(CommitPreconditionError):
    """Current governance revalidation did not authorize execution."""


def require(condition, message):

    if not condition:
        raise CommitPreconditionError(message)


@dataclass(frozen=True)
class CommitValidationContext:
    """
    Read-only evaluation inputs for the trusted revalidation provider.

    Registry access must be used for lookup only.
    """

    state: DigitalTwinState

    event: FeedbackEvent

    transition: StateTransition

    decision: InboundDecisionRecord

    policy_set: PolicySet

    configuration: LoadedDomainConfiguration

    registries: RegistryStore

    applied_at: datetime


def committed_execution_id(transition_id):

    digest = hashlib.sha256(
        transition_id.encode("utf-8")
    ).hexdigest()

    return f"EXEC-COMMIT-{digest}"


class CommitCoordinator:

    def __init__(
        self,
        connection: sqlite3.Connection,
        policy_provider,
        configuration_provider,
        revalidator,
    ):

        if not all(
            callable(provider)
            for provider in (
                policy_provider,
                configuration_provider,
                revalidator,
            )
        ):

            raise TypeError(
                "Policy, configuration and revalidation "
                "providers are mandatory"
            )

        self.connection = connection

        self.policy_provider = policy_provider

        self.configuration_provider = (
            configuration_provider
        )

        self.revalidator = revalidator

        self.requests = RequestStore(connection)

        self.decisions = GovernanceDecisionStore(
            connection
        )

        self.registries = RegistryStore(connection)

        self.states = DigitalTwinStateStore(connection)

        self.commits = CommittedTransitionStore(
            connection
        )

        self.executions = ExecutionStore(connection)

        self.audits = AuditStore(connection)

    def _validate_registry_versions(
        self,
        decision,
    ):

        repositories = {
            RegistryKind.SOURCE: self.registries.sources,
            RegistryKind.EVIDENCE: self.registries.evidence,
            RegistryKind.VERIFICATION: self.registries.verification,
            RegistryKind.AUTHORIZATION: self.registries.authorizations,
        }

        for reference in decision.binding.registry_bindings:

            actual = repositories[
                reference.registry
            ].get_latest(
                reference.record_id
            )

            require(
                actual is not None
                and actual.record_version
                == reference.record_version
                and contract_digest(actual)
                == reference.record_sha256,
                f"Current registry binding changed: "
                f"{reference.record_id}",
            )

    def _require_source_binding(
        self,
        decision,
        source_id,
    ):

        require(
            any(
                reference.registry == RegistryKind.SOURCE
                and reference.record_id == source_id
                for reference in decision.binding.registry_bindings
            ),
            f"Required source binding missing: {source_id}",
        )

        source = self.registries.sources.get_latest(
            source_id
        )

        require(
            source is not None
            and source.status == SourceStatus.ACTIVE,
            f"Source unavailable or inactive: {source_id}",
        )

        require(
            any(
                context.patient_id
                == decision.binding.patient_id
                and context.domain_id
                == decision.binding.domain_id
                for context in source.contexts
            ),
            "Registered source context mismatch",
        )

        return source

    def _validate_common_authority(
        self,
        event,
        transition,
        decision,
        applied_at,
    ):

        source = self._require_source_binding(
            decision,
            transition.source_id,
        )

        require(
            SourceCapability.SUBMIT_FEEDBACK
            in source.capabilities,
            "Source cannot submit feedback",
        )

        require(
            FeedbackKind(event.kind)
            in source.allowed_feedback_kinds,
            "Feedback kind not registered for source",
        )

        allowed_actions = {
            action.value
            for action in source.allowed_actions
        }

        for operation in transition.operations:

            require(
                operation.action.value in allowed_actions,
                "Operation not registered for source",
            )

            if (
                operation.target.category
                != StateCategory.CLINICAL_RELEVANT
            ):
                continue

            authorization_id = (
                operation.claims.authorization_id
            )

            require(
                authorization_id is not None,
                "Restricted operation lacks authorization",
            )

            require(
                any(
                    reference.registry
                    == RegistryKind.AUTHORIZATION
                    and reference.record_id == authorization_id
                    for reference in decision.binding.registry_bindings
                ),
                "Restricted authorization binding missing",
            )

            authorization = (
                self.registries.authorizations.get_latest(
                    authorization_id
                )
            )

            require(
                authorization is not None
                and authorization.status
                == AuthorizationStatus.ACTIVE
                and authorization.valid_from
                <= applied_at
                < authorization.expires_at,
                "Restricted authorization is not currently valid",
            )

            scope = authorization.scope

            require(
                scope.direction == Direction.INBOUND
                and scope.patient_id == transition.patient_id
                and scope.domain_id == transition.domain_id
                and authorization.subject_source_id
                == transition.source_id
                and scope.action.value
                == operation.action.value,
                "Basic authorization scope mismatch",
            )

            issuer = self._require_source_binding(
                decision,
                authorization.issuer_source_id,
            )

            require(
                issuer.role == SourceRole.HEALTHCARE_AUTHORITY
                and SourceCapability.ISSUE_AUTHORIZATION
                in issuer.capabilities,
                "Authorization issuer lacks required authority",
            )

    def _active_policy(self, decision):

        binding = decision.binding

        policy = self.policy_provider(
            binding.variant,
            binding.domain_id,
        )

        require(
            isinstance(policy, PolicySet),
            "Policy provider returned invalid policy set",
        )

        policy = PolicySet.model_validate(
            policy.model_dump(mode="json")
        )

        require(
            policy.variant == binding.variant
            and policy.policy_set_id == binding.policy_set_id
            and policy.policy_set_version
            == binding.policy_set_version
            and contract_digest(policy)
            == binding.policy_set_sha256,
            "Active policy set differs from registered decision",
        )

        return policy

    def _require_revalidation(
        self,
        context,
    ):

        fresh = self.revalidator(context)

        if not isinstance(
            fresh,
            InboundDecisionRecord,
        ):

            raise CommitRevalidationError(
                "Revalidation did not return an inbound decision"
            )

        fresh = InboundDecisionRecord.model_validate(
            fresh.model_dump(mode="json")
        )

        if (
            fresh.outcome
            != InboundDecision.AUTHORIZE_UPDATE
        ):

            raise CommitRevalidationError(
                "Current governance revalidation denied commit"
            )

        if fresh.binding != context.decision.binding:

            raise CommitRevalidationError(
                "Current revalidation binding differs"
            )

        if (
            fresh.evaluated_at != context.applied_at
            or fresh.valid_until is None
            or fresh.valid_until <= context.applied_at
        ):

            raise CommitRevalidationError(
                "Current revalidation timestamp is invalid"
            )

    def _persist_snapshot(
        self,
        before,
        after,
    ):

        self.connection.execute(
            """
            INSERT INTO digital_twin_states (
                patient_id,
                domain_id,
                state_version,
                state_sha256,
                state_json
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                after.patient_id,
                after.domain_id,
                after.state_version,
                contract_digest(after),
                after.model_dump_json(),
            ),
        )

        cursor = self.connection.execute(
            """
            UPDATE digital_twin_current
            SET state_version = ?
            WHERE patient_id = ?
              AND domain_id = ?
              AND state_version = ?
            """,
            (
                after.state_version,
                before.patient_id,
                before.domain_id,
                before.state_version,
            ),
        )

        require(
            cursor.rowcount == 1,
            "Atomic state version update failed",
        )

    def _persist_commit_record(self, record):

        self.connection.execute(
            """
            INSERT INTO committed_transitions (
                transition_id,
                source_id,
                event_id,
                patient_id,
                domain_id,
                decision_id,
                execution_id,
                state_version_before,
                state_version_after,
                event_content_sha256,
                transition_sha256,
                committed_at
            )
            VALUES (
                :transition_id,
                :source_id,
                :event_id,
                :patient_id,
                :domain_id,
                :decision_id,
                :execution_id,
                :state_version_before,
                :state_version_after,
                :event_content_sha256,
                :transition_sha256,
                :committed_at
            )
            """,
            record.model_dump(mode="json"),
        )

    def commit(
        self,
        transition: StateTransition,
        event: FeedbackEvent,
        decision_id: str,
        applied_at,
    ) -> ExecutionResult:

        applied_at = TypeAdapter(
            UtcTimestamp
        ).validate_python(applied_at)

        with write_transaction(self.connection):

            resolution = self.commits.resolve(
                transition,
                event,
            )

            if (
                resolution.status
                == IdempotencyStatus.EXACT_REPLAY
            ):

                committed = resolution.committed_transition

                if committed.decision_id != decision_id:

                    raise CommitConflictError(
                        "Replay decision identity mismatch"
                    )

                previous = self.executions.get(
                    committed.execution_id
                )

                return ExecutionResult(
                    record=previous,
                    persisted=True,
                    replayed=True,
                )

            if resolution.status != IdempotencyStatus.NEW:

                raise CommitConflictError(
                    resolution.status.value
                )

            persisted_transition = (
                self.requests.transitions.get(
                    transition.transition_id
                )
            )

            persisted_event = self.requests.feedback.get(
                event.source_id,
                event.event_id,
            )

            require(
                persisted_transition is not None
                and persisted_event is not None,
                "Persisted request or feedback event missing",
            )

            require(
                contract_digest(persisted_transition)
                == contract_digest(transition)
                and feedback_content_digest(persisted_event)
                == feedback_content_digest(event),
                "Persisted request content mismatch",
            )

            transition = persisted_transition

            event = persisted_event

            decision = self.decisions.get(
                decision_id
            )

            require(
                isinstance(decision, InboundDecisionRecord)
                and decision.outcome
                == InboundDecision.AUTHORIZE_UPDATE,
                "Registered authorizing inbound decision required",
            )

            require(
                decision.binding.request_id
                == transition.transition_id
                and decision.binding.request_sha256
                == contract_digest(transition)
                and decision.binding.event_content_sha256
                == feedback_content_digest(event),
                "Registered decision request binding mismatch",
            )

            require(
                decision.valid_until is not None
                and decision.evaluated_at
                <= applied_at
                < decision.valid_until,
                "Registered decision is outside validity period",
            )

            before = self.states.require_current_version(
                transition.patient_id,
                transition.domain_id,
                transition.expected_state_version,
            )

            policy = self._active_policy(decision)

            configuration = (
                self.configuration_provider(
                    transition.domain_id
                )
            )

            require(
                isinstance(
                    configuration,
                    LoadedDomainConfiguration,
                ),
                "Domain configuration provider returned invalid data",
            )

            self._validate_registry_versions(decision)

            self._validate_common_authority(
                event,
                transition,
                decision,
                applied_at,
            )

            context = CommitValidationContext(
                state=before,
                event=event,
                transition=transition,
                decision=decision,
                policy_set=policy,
                configuration=configuration,
                registries=self.registries,
                applied_at=applied_at,
            )

            self._require_revalidation(context)

            self._validate_registry_versions(decision)

            after = build_next_state(
                before,
                event,
                transition,
                decision,
                configuration,
                applied_at,
            )

            execution = ExecutionRecord(
                execution_id=committed_execution_id(
                    transition.transition_id
                ),
                direction=Direction.INBOUND,
                request_id=transition.transition_id,
                request_sha256=contract_digest(transition),
                patient_id=transition.patient_id,
                domain_id=transition.domain_id,
                decision_id=decision.decision_id,
                status=ExecutionStatus.COMMITTED,
                executed_at=applied_at,
                reason_code="STATE_COMMITTED",
                state_version_before=before.state_version,
                state_version_after=after.state_version,
            )

            commit_record = CommittedTransitionRecord(
                transition_id=transition.transition_id,
                source_id=event.source_id,
                event_id=event.event_id,
                patient_id=transition.patient_id,
                domain_id=transition.domain_id,
                decision_id=decision.decision_id,
                execution_id=execution.execution_id,
                state_version_before=before.state_version,
                state_version_after=after.state_version,
                event_content_sha256=feedback_content_digest(
                    event
                ),
                transition_sha256=contract_digest(transition),
                committed_at=applied_at,
            )

            self._persist_snapshot(
                before,
                after,
            )

            inserted = make_execution_repository(
                self.connection
            ).append_in_transaction(execution)

            require(
                inserted,
                "Unexpected existing committed execution",
            )

            audit_inserted = (
                self.audits.record_execution_in_transaction(
                    execution
                )
            )

            require(
                audit_inserted,
                "Unexpected existing committed execution audit",
            )

            self._persist_commit_record(
                commit_record
            )

            require(
                self.commits.get_by_transition(
                    transition.transition_id
                ) == commit_record,
                "Final committed-transition verification failed",
            )

            return ExecutionResult(
                record=execution,
                persisted=True,
                replayed=False,
            )
