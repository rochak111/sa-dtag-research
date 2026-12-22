"""Transaction-scoped governance evaluation context."""

from __future__ import annotations

import sqlite3

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Iterator

from pydantic import TypeAdapter

from sa_dtag.schemas.common import (
    Direction,
    UtcTimestamp,
)

from sa_dtag.schemas.authority import OperationAction

from sa_dtag.schemas.requests import (
    RecommendationCandidate,
    FeedbackEvent,
    StateTransition,
    contract_digest,
)

from sa_dtag.schemas.state import DigitalTwinState

from sa_dtag.schemas.domain import LoadedDomainConfiguration

from sa_dtag.schemas.governance import (
    PolicySet,
    ExperimentalVariant,
)

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.persistence.commit_store import (
    CommittedTransitionStore,
    IdempotencyResult,
)

from sa_dtag.governance.bindings import (
    build_request_binding_fields,
)

from sa_dtag.governance.registry_resolution import (
    RegistryResolver,
    registry_resolution_scope,
)


GovernanceRequest = (
    RecommendationCandidate | StateTransition
)


_TIMESTAMP_ADAPTER = TypeAdapter(UtcTimestamp)


class GovernanceContextError(RuntimeError):
    """A governance evaluation context could not be established."""


@dataclass(frozen=True, slots=True)
class GovernanceEvaluationContext:
    """
    Consistent inputs for one governance evaluation.

    The context establishes provenance and data availability.

    It does not approve recommendations or authorize
    state transitions.
    """

    request: GovernanceRequest

    state: DigitalTwinState | None

    event: FeedbackEvent | None

    policy_set: PolicySet

    configuration: LoadedDomainConfiguration

    evaluated_at: datetime

    registries: RegistryResolver

    idempotency: IdempotencyResult | None

    @property
    def direction(self) -> Direction:

        if isinstance(
            self.request,
            RecommendationCandidate,
        ):

            return Direction.OUTBOUND

        return Direction.INBOUND

    @property
    def variant(self) -> ExperimentalVariant:

        return self.policy_set.variant

    @property
    def patient_id(self) -> str:

        return self.request.patient_id

    @property
    def domain_id(self) -> str:

        return self.request.domain_id

    @property
    def source_id(self) -> str:

        return self.request.source_id

    @property
    def request_id(self) -> str:

        if isinstance(
            self.request,
            RecommendationCandidate,
        ):

            return self.request.candidate_id

        return self.request.transition_id

    @property
    def expected_state_version(self) -> int:

        return self.request.expected_state_version

    @property
    def operation_actions(
        self,
    ) -> tuple[OperationAction, ...]:

        if isinstance(
            self.request,
            RecommendationCandidate,
        ):

            return (
                OperationAction(self.request.action),
            )

        return tuple(
            dict.fromkeys(
                OperationAction(operation.action)
                for operation in self.request.operations
            )
        )

    def request_binding_fields(self) -> dict:
        """
        Derive exact request binding fields.

        Registry bindings and policy-set bindings are added
        during decision construction in a later component.
        """

        return build_request_binding_fields(
            self.request,
            self.event,
        )


def _resolve_persisted_request(
    connection: sqlite3.Connection,
    request: GovernanceRequest,
) -> GovernanceRequest:

    requests = RequestStore(connection)

    if isinstance(
        request,
        RecommendationCandidate,
    ):

        persisted = requests.candidates.get(
            request.candidate_id
        )

    elif isinstance(
        request,
        StateTransition,
    ):

        persisted = requests.transitions.get(
            request.transition_id
        )

    else:

        raise GovernanceContextError(
            "Unsupported governance request type."
        )

    if persisted is None:

        raise GovernanceContextError(
            "The governance request has not been persisted."
        )

    if contract_digest(persisted) != contract_digest(request):

        raise GovernanceContextError(
            "Supplied request differs from the persisted request."
        )

    return persisted


@contextmanager
def governance_evaluation_scope(
    connection: sqlite3.Connection,
    request: GovernanceRequest,
    policy_set: PolicySet,
    configuration: LoadedDomainConfiguration,
    evaluated_at: datetime,
) -> Iterator[GovernanceEvaluationContext]:
    """
    Construct one transaction-scoped governance context.

    Transaction ownership remains with the caller.

    No governance decisions, execution records or state
    modifications are created by this component.
    """

    if not connection.in_transaction:

        raise GovernanceContextError(
            "Governance context requires an active transaction."
        )

    if not isinstance(policy_set, PolicySet):

        raise GovernanceContextError(
            "Invalid policy-set configuration."
        )

    if not isinstance(
        configuration,
        LoadedDomainConfiguration,
    ):

        raise GovernanceContextError(
            "Invalid domain configuration."
        )

    evaluation_time = (
        _TIMESTAMP_ADAPTER.validate_python(evaluated_at)
    )

    persisted_request = _resolve_persisted_request(
        connection,
        request,
    )

    if (
        configuration.domain.domain_id
        != persisted_request.domain_id
    ):

        raise GovernanceContextError(
            "Domain configuration does not match the request."
        )

    state_store = DigitalTwinStateStore(connection)

    state = state_store.get_current(
        persisted_request.patient_id,
        persisted_request.domain_id,
    )

    event = None

    idempotency = None

    if isinstance(
        persisted_request,
        StateTransition,
    ):

        requests = RequestStore(connection)

        event = requests.feedback.get(
            persisted_request.source_id,
            persisted_request.event_id,
        )

        if event is None:

            raise GovernanceContextError(
                "The inbound request has no persisted feedback event."
            )

        committed = CommittedTransitionStore(connection)

        idempotency = committed.resolve(
            persisted_request,
            event,
        )

    # Ensure the exact request binding can be constructed.
    # Missing state and semantic context inconsistencies are
    # deliberately preserved for the applicable policies.

    build_request_binding_fields(
        persisted_request,
        event,
    )

    with registry_resolution_scope(
        connection
    ) as registries:

        yield GovernanceEvaluationContext(
            request=persisted_request,
            state=state,
            event=event,
            policy_set=policy_set,
            configuration=configuration,
            evaluated_at=evaluation_time,
            registries=registries,
            idempotency=idempotency,
        )
