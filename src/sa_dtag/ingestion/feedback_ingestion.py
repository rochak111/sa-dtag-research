"""Synthetic feedback acquisition and state-transition proposals."""

import hashlib
import sqlite3

from dataclasses import dataclass
from datetime import datetime

from pydantic import TypeAdapter

from sa_dtag.digital_twin.state_application import (
    StateApplicationError,
    validate_operation_templates,
)

from sa_dtag.persistence.database import write_transaction
from sa_dtag.persistence.execution_store import AuditStore
from sa_dtag.persistence.records import RecordIntegrityError
from sa_dtag.persistence.request_store import RequestStore
from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.schemas.common import (
    Direction,
    StateCategory,
    UtcTimestamp,
)

from sa_dtag.schemas.domain import LoadedDomainConfiguration

from sa_dtag.schemas.governance import (
    FailureStage,
    GovernanceProcessingFailure,
)

from sa_dtag.schemas.requests import (
    ActivityFeedbackPayload,
    FeedbackEvent,
    ObservationFeedbackPayload,
    ObservationValue,
    ParticipationValue,
    PermissionFeedbackPayload,
    PermissionValue,
    RestrictionFeedbackPayload,
    RestrictionValue,
    StateAction,
    StateOperation,
    StateTarget,
    StateTransition,
    contract_digest,
    feedback_content_digest,
)

from sa_dtag.schemas.state import ParticipationKind


class FeedbackClassificationError(ValueError):

    def __init__(self, reason_code: str):

        super().__init__(reason_code)

        self.reason_code = reason_code


def transition_identity(event: FeedbackEvent) -> str:

    return f"TRN-{feedback_content_digest(event)}"


def _engagement_operations(event, configuration):

    payload = event.payload

    activity = next(
        (
            item
            for item in configuration.domain.activities
            if item.activity_id == payload.activity_id
        ),
        None,
    )

    if activity is None:

        raise FeedbackClassificationError(
            "ACTIVITY_NOT_CONFIGURED"
        )

    participation_kind = (
        ParticipationKind.COMPLETION
        if event.kind == "ACTIVITY_COMPLETION"
        else ParticipationKind.SELF_REPORTED_COMPLETION
    )

    return (
        StateOperation(
            target=StateTarget(
                category=StateCategory.ENGAGEMENT,
                attribute="completed_activities",
            ),
            action=StateAction.INCREMENT,
            value=1,
        ),
        StateOperation(
            target=StateTarget(
                category=StateCategory.ENGAGEMENT,
                attribute="engagement_points",
            ),
            action=StateAction.INCREMENT,
            value=activity.reward_points,
        ),
        StateOperation(
            target=StateTarget(
                category=StateCategory.ENGAGEMENT,
                attribute="participation_history",
                resource_id=event.event_id,
            ),
            action=StateAction.APPEND,
            value=ParticipationValue(
                kind="PARTICIPATION_REFERENCE",
                activity_id=payload.activity_id,
                participation_kind=participation_kind,
                recorded_at=event.occurred_at,
            ),
        ),
    )


def _restricted_operations(event):

    payload = event.payload

    if isinstance(payload, ObservationFeedbackPayload):

        attribute = "observations"

        resource_id = payload.observation_id

        action = StateAction.APPEND

        value = ObservationValue(
            kind="OBSERVATION_REFERENCE",
            observation_id=resource_id,
            observed_at=event.occurred_at,
        )

    elif isinstance(payload, PermissionFeedbackPayload):

        attribute = "permissions"

        resource_id = payload.permission_id

        action = StateAction.UPSERT

        value = PermissionValue(
            kind="PERMISSION_REFERENCE",
            permission_id=resource_id,
            activity_id=payload.activity_id,
            status=payload.requested_status,
        )

    elif isinstance(payload, RestrictionFeedbackPayload):

        attribute = "restrictions"

        resource_id = payload.restriction_id

        action = StateAction.UPSERT

        value = RestrictionValue(
            kind="RESTRICTION_REFERENCE",
            restriction_id=resource_id,
        )

    else:

        raise FeedbackClassificationError(
            "UNSUPPORTED_FEEDBACK_KIND"
        )

    return (
        StateOperation(
            target=StateTarget(
                category=StateCategory.CLINICAL_RELEVANT,
                attribute=attribute,
                resource_id=resource_id,
            ),
            action=action,
            value=value,

            # Claimed identifiers are not established authority.
            claims=event.claims,
        ),
    )


def classify_feedback(
    event: FeedbackEvent,
    configuration: LoadedDomainConfiguration,
    *,
    expected_state_version: int,
    requested_at: datetime,
) -> StateTransition:

    event = FeedbackEvent.model_validate(
        event.model_dump(mode="json")
    )

    if (
        not isinstance(
            configuration,
            LoadedDomainConfiguration,
        )
        or configuration.domain.domain_id != event.domain_id
        or not configuration.domain.synthetic_only
    ):

        raise FeedbackClassificationError(
            "DOMAIN_CONFIGURATION_MISMATCH"
        )

    if not any(
        definition.kind == event.kind
        for definition in configuration.feedback_catalogue.definitions
    ):

        raise FeedbackClassificationError(
            "FEEDBACK_KIND_NOT_CONFIGURED"
        )

    if isinstance(event.payload, ActivityFeedbackPayload):

        operations = _engagement_operations(
            event,
            configuration,
        )

    else:

        operations = _restricted_operations(event)

    proposal = StateTransition(
        transition_id=transition_identity(event),
        event_id=event.event_id,
        source_id=event.source_id,
        patient_id=event.patient_id,
        domain_id=event.domain_id,
        expected_state_version=expected_state_version,
        requested_at=requested_at,
        operations=operations,
    )

    try:

        validate_operation_templates(
            configuration,
            event,
            proposal,
        )

    except StateApplicationError as exc:

        raise FeedbackClassificationError(
            "OPERATION_TEMPLATE_MISMATCH"
        ) from exc

    # Authority, verification, freshness and semantic eligibility
    # remain independent governance responsibilities.

    return proposal


@dataclass(frozen=True, slots=True)
class FeedbackIngestionResult:

    event: FeedbackEvent

    event_inserted: bool

    transition: StateTransition | None = None

    transition_inserted: bool = False

    failure: GovernanceProcessingFailure | None = None

    failure_audit_id: str | None = None


class FeedbackIngestionService:
    """Persist raw feedback and propose, but never commit, state changes."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        configuration_provider,
    ):

        if not callable(configuration_provider):

            raise TypeError(
                "A configuration provider is required."
            )

        self.connection = connection

        self.configuration_provider = configuration_provider

        self.requests = RequestStore(connection)

        self.states = DigitalTwinStateStore(connection)

        self.audits = AuditStore(connection)

    def ingest(
        self,
        event: FeedbackEvent,
        requested_at: datetime,
    ) -> FeedbackIngestionResult:

        if self.connection.in_transaction:

            raise RuntimeError(
                "Ingestion requires transaction ownership."
            )

        if not isinstance(event, FeedbackEvent):

            raise TypeError(
                "A validated feedback event is required."
            )

        event = FeedbackEvent.model_validate(
            event.model_dump(mode="json")
        )

        requested_at = TypeAdapter(
            UtcTimestamp
        ).validate_python(requested_at)

        # Preserve raw feedback independently of classification.

        event_inserted = self.requests.feedback.append(event)

        canonical = self.requests.feedback.get(
            event.source_id,
            event.event_id,
        )

        if canonical is None or (
            feedback_content_digest(canonical)
            != feedback_content_digest(event)
        ):

            raise RecordIntegrityError(
                "Persisted feedback verification failed."
            )

        try:

            with write_transaction(self.connection):

                existing = self.requests.transitions.get(
                    transition_identity(canonical)
                )

                if existing is not None:

                    if (
                        existing.event_id != canonical.event_id
                        or existing.source_id != canonical.source_id
                        or existing.patient_id != canonical.patient_id
                        or existing.domain_id != canonical.domain_id
                    ):

                        raise RecordIntegrityError(
                            "Stored ingestion proposal context mismatch."
                        )

                    return FeedbackIngestionResult(
                        event=canonical,
                        event_inserted=event_inserted,
                        transition=existing,
                    )

                state = self.states.get_current(
                    canonical.patient_id,
                    canonical.domain_id,
                )

                if state is None:

                    raise FeedbackClassificationError(
                        "STATE_UNAVAILABLE"
                    )

                try:

                    configuration = self.configuration_provider(
                        canonical.domain_id
                    )

                except Exception as exc:

                    raise FeedbackClassificationError(
                        "DOMAIN_CONFIGURATION_UNAVAILABLE"
                    ) from exc

                proposal = classify_feedback(
                    canonical,
                    configuration,
                    expected_state_version=state.state_version,
                    requested_at=requested_at,
                )

                inserted = (
                    self.requests.transitions
                    .append_in_transaction(proposal)
                )

                if not inserted or (
                    self.requests.transitions.get(
                        proposal.transition_id
                    ) != proposal
                ):

                    raise RecordIntegrityError(
                        "Ingestion proposal verification failed."
                    )

                return FeedbackIngestionResult(
                    event=canonical,
                    event_inserted=event_inserted,
                    transition=proposal,
                    transition_inserted=True,
                )

        except FeedbackClassificationError as exc:

            failure = GovernanceProcessingFailure(
                stage=FailureStage.INGESTION,
                direction=Direction.INBOUND,
                request_id=canonical.event_id,
                reason_code=exc.reason_code,
                occurred_at=requested_at,
            )

            identity = (
                feedback_content_digest(canonical)
                + contract_digest(failure)
            )

            audit_id = (
                "AUD-ING-"
                + hashlib.sha256(
                    identity.encode("ascii")
                ).hexdigest()
            )

            self.audits.record_processing_failure(
                audit_id,
                failure,
            )

            return FeedbackIngestionResult(
                event=canonical,
                event_inserted=event_inserted,
                failure=failure,
                failure_audit_id=audit_id,
            )
