"""Deterministic construction of proposed digital twin snapshots."""

from pydantic import TypeAdapter

from sa_dtag.governance.bindings import (
    build_request_binding_fields,
)

from sa_dtag.schemas.common import (
    InboundDecision,
    StateCategory,
    UtcTimestamp,
)

from sa_dtag.schemas.domain import (
    LoadedDomainConfiguration,
)

from sa_dtag.schemas.governance import (
    InboundDecisionRecord,
    RegistryKind,
)

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    ObservationValue,
    ParticipationValue,
    PermissionValue,
    RestrictionValue,
    StateTransition,
)

from sa_dtag.schemas.state import (
    ActivityPermissionReference,
    AdmissionOrigin,
    ClinicalObservationReference,
    ClinicalRelevantState,
    ClinicalRestrictionReference,
    DigitalTwinState,
    EngagementRecord,
    EngagementState,
    ParticipationKind,
)


class StateApplicationError(ValueError):
    """An authorized proposed state cannot be safely constructed."""


def require(condition, message):

    if not condition:
        raise StateApplicationError(message)


def enum_value(value):

    return getattr(value, "value", value)


def find_activity(configuration, activity_id):

    for activity in configuration.domain.activities:

        if activity.activity_id == activity_id:
            return activity

    raise StateApplicationError(
        f"Unknown configured activity: {activity_id}"
    )


def validate_operation_templates(
    configuration,
    event,
    transition,
):

    kind = enum_value(event.kind)

    definition = next(
        (
            item
            for item in configuration.feedback_catalogue.definitions
            if enum_value(item.kind) == kind
        ),
        None,
    )

    require(
        definition is not None,
        "Feedback definition not configured",
    )

    for operation in transition.operations:

        permitted = any(
            template.category == operation.target.category
            and template.attribute == operation.target.attribute
            and enum_value(template.action)
            == enum_value(operation.action)
            and (
                not template.resource_reference_required
                or operation.target.resource_id is not None
            )
            for template in definition.allowed_operations
        )

        require(
            permitted,
            "Requested operation is outside domain template",
        )


def require_authorization_reference(
    operation,
    decision,
):

    authorization_id = (
        operation.claims.authorization_id
    )

    require(
        authorization_id is not None,
        "Restricted operation requires authorization reference",
    )

    require(
        any(
            reference.registry
            == RegistryKind.AUTHORIZATION
            and reference.record_id == authorization_id
            for reference in decision.binding.registry_bindings
        ),
        "Authorization reference is not bound to decision",
    )

    return authorization_id


def apply_engagement(
    state,
    event,
    transition,
    configuration,
):

    activity = find_activity(
        configuration,
        event.payload.activity_id,
    )

    feedback_kind = enum_value(event.kind)

    participation_kind = (
        ParticipationKind.COMPLETION
        if feedback_kind == "ACTIVITY_COMPLETION"
        else ParticipationKind.SELF_REPORTED_COMPLETION
    )

    completion_kinds = {
        enum_value(kind)
        for kind in activity.completion_kinds
    }

    require(
        participation_kind.value in completion_kinds
        or feedback_kind in completion_kinds,
        "Activity does not support requested completion kind",
    )

    operations = {
        operation.target.attribute: operation
        for operation in transition.operations
    }

    require(
        len(transition.operations) == 3
        and set(operations) == {
            "completed_activities",
            "engagement_points",
            "participation_history",
        },
        "Incomplete or unexpected engagement operation bundle",
    )

    completion = operations["completed_activities"]

    reward = operations["engagement_points"]

    participation = operations["participation_history"]

    require(
        enum_value(completion.action) == "INCREMENT"
        and completion.target.resource_id is None
        and type(completion.value) is int
        and completion.value == 1,
        "Invalid completion increment",
    )

    require(
        enum_value(reward.action) == "INCREMENT"
        and reward.target.resource_id is None
        and type(reward.value) is int
        and reward.value == activity.reward_points,
        "Engagement reward does not match catalogue",
    )

    require(
        enum_value(participation.action) == "APPEND"
        and isinstance(
            participation.value,
            ParticipationValue,
        )
        and participation.target.resource_id == event.event_id
        and participation.value.activity_id
        == event.payload.activity_id
        and participation.value.participation_kind
        == participation_kind
        and participation.value.recorded_at
        == event.occurred_at,
        "Participation reference does not match event",
    )

    require(
        not any(
            record.event_id == event.event_id
            and record.source_id == event.source_id
            for record in state.engagement.participation_history
        ),
        "Participation reference already exists",
    )

    record = EngagementRecord(
        event_id=event.event_id,
        source_id=event.source_id,
        activity_id=activity.activity_id,
        participation_kind=participation_kind,
        recorded_at=event.occurred_at,
    )

    return EngagementState(
        completed_activities=(
            state.engagement.completed_activities + 1
        ),
        engagement_points=(
            state.engagement.engagement_points
            + activity.reward_points
        ),
        participation_history=(
            *state.engagement.participation_history,
            record,
        ),
    )


def replace_reference(
    existing,
    new_record,
    identifier,
):

    record_id = getattr(new_record, identifier)

    found = False

    result = []

    for record in existing:

        if getattr(record, identifier) == record_id:

            result.append(new_record)

            found = True

        else:

            result.append(record)

    if not found:

        result.append(new_record)

    return tuple(result)


def apply_restricted(
    state,
    event,
    transition,
    decision,
    configuration,
):

    require(
        len(transition.operations) == 1,
        "Restricted feedback requires exactly one operation",
    )

    operation = transition.operations[0]

    require(
        operation.target.category
        == StateCategory.CLINICAL_RELEVANT,
        "Restricted operation targets incorrect state category",
    )

    authorization_id = require_authorization_reference(
        operation,
        decision,
    )

    clinical = state.clinical_relevant

    kind = enum_value(event.kind)

    reference_fields = {
        "authorization_id": authorization_id,
        "origin": AdmissionOrigin.GOVERNED_TRANSITION,
        "decision_id": decision.decision_id,
    }

    if kind == "OBSERVATION_REPORTED":

        require(
            operation.target.attribute == "observations"
            and enum_value(operation.action) == "APPEND"
            and isinstance(
                operation.value,
                ObservationValue,
            ),
            "Invalid observation operation",
        )

        observation_id = event.payload.observation_id

        require(
            operation.target.resource_id == observation_id
            and operation.value.observation_id == observation_id
            and operation.value.observed_at
            == event.occurred_at,
            "Observation reference does not match event",
        )

        evidence_id = operation.claims.evidence_id

        verification_id = operation.claims.verification_id

        require(
            evidence_id is not None
            and verification_id is not None,
            "Observation reference requires evidence "
            "and verification identifiers",
        )

        require(
            not any(
                reference.observation_id == observation_id
                or (
                    reference.event_id == event.event_id
                    and reference.source_id == event.source_id
                )
                for reference in clinical.observations
            ),
            "Observation reference already exists",
        )

        reference = ClinicalObservationReference(
            observation_id=observation_id,
            event_id=event.event_id,
            source_id=event.source_id,
            evidence_id=evidence_id,
            verification_id=verification_id,
            observed_at=operation.value.observed_at,
            **reference_fields,
        )

        return ClinicalRelevantState(
            observations=(
                *clinical.observations,
                reference,
            ),
            permissions=clinical.permissions,
            restrictions=clinical.restrictions,
        )

    if kind == "PERMISSION_CHANGE_REQUEST":

        require(
            operation.target.attribute == "permissions"
            and enum_value(operation.action) == "UPSERT"
            and isinstance(
                operation.value,
                PermissionValue,
            ),
            "Invalid permission operation",
        )

        value = operation.value

        require(
            operation.target.resource_id == event.payload.permission_id
            and value.permission_id == event.payload.permission_id
            and value.activity_id == event.payload.activity_id
            and value.status == event.payload.requested_status,
            "Permission value does not match event",
        )

        find_activity(
            configuration,
            value.activity_id,
        )

        require(
            not any(
                reference.permission_id == value.permission_id
                and reference.activity_id != value.activity_id
                for reference in clinical.permissions
            ),
            "Permission identity cannot change activity",
        )

        reference = ActivityPermissionReference(
            permission_id=value.permission_id,
            activity_id=value.activity_id,
            status=value.status,
            **reference_fields,
        )

        return ClinicalRelevantState(
            observations=clinical.observations,
            permissions=replace_reference(
                clinical.permissions,
                reference,
                "permission_id",
            ),
            restrictions=clinical.restrictions,
        )

    if kind == "RESTRICTION_CHANGE_REQUEST":

        require(
            operation.target.attribute == "restrictions"
            and enum_value(operation.action) == "UPSERT"
            and isinstance(
                operation.value,
                RestrictionValue,
            ),
            "Invalid restriction operation",
        )

        require(
            operation.target.resource_id
            == event.payload.restriction_id
            and operation.value.restriction_id
            == event.payload.restriction_id,
            "Restriction reference does not match event",
        )

        reference = ClinicalRestrictionReference(
            restriction_id=event.payload.restriction_id,
            **reference_fields,
        )

        return ClinicalRelevantState(
            observations=clinical.observations,
            permissions=clinical.permissions,
            restrictions=replace_reference(
                clinical.restrictions,
                reference,
                "restriction_id",
            ),
        )

    raise StateApplicationError(
        f"Unsupported restricted feedback kind: {kind}"
    )


def build_next_state(
    current_state: DigitalTwinState,
    event: FeedbackEvent,
    transition: StateTransition,
    decision: InboundDecisionRecord,
    configuration: LoadedDomainConfiguration,
    applied_at,
) -> DigitalTwinState:
    """
    Construct a proposed next-state snapshot without persistence.

    This function does not independently establish governance
    authority or permission to execute.
    """

    current_state = DigitalTwinState.model_validate(
        current_state.model_dump(mode="json")
    )

    event = FeedbackEvent.model_validate(
        event.model_dump(mode="json")
    )

    transition = StateTransition.model_validate(
        transition.model_dump(mode="json")
    )

    decision = InboundDecisionRecord.model_validate(
        decision.model_dump(mode="json")
    )

    applied_at = TypeAdapter(
        UtcTimestamp
    ).validate_python(applied_at)

    require(
        decision.outcome == InboundDecision.AUTHORIZE_UPDATE,
        "State application requires authorizing decision",
    )

    require(
        decision.valid_until is not None
        and decision.evaluated_at
        <= applied_at
        < decision.valid_until,
        "Decision is outside its validity period",
    )

    expected_fields = build_request_binding_fields(
        transition,
        event,
    )

    for field, expected in expected_fields.items():

        require(
            getattr(decision.binding, field) == expected,
            f"Decision binding mismatch: {field}",
        )

    require(
        current_state.patient_id == transition.patient_id
        and current_state.domain_id == transition.domain_id
        and event.patient_id == transition.patient_id
        and event.domain_id == transition.domain_id,
        "State, event and transition context mismatch",
    )

    require(
        transition.expected_state_version
        == current_state.state_version,
        "Expected state version does not match current state",
    )

    require(
        configuration.domain.domain_id
        == current_state.domain_id,
        "Domain configuration does not match state",
    )

    require(
        current_state.updated_at <= applied_at
        and event.occurred_at
        <= event.received_at
        <= transition.requested_at
        <= applied_at,
        "State application timestamp mismatch",
    )

    validate_operation_templates(
        configuration,
        event,
        transition,
    )

    kind = enum_value(event.kind)

    if kind in (
        "ACTIVITY_COMPLETION",
        "SELF_REPORTED_COMPLETION",
    ):

        engagement = apply_engagement(
            current_state,
            event,
            transition,
            configuration,
        )

        clinical = current_state.clinical_relevant

    else:

        engagement = current_state.engagement

        clinical = apply_restricted(
            current_state,
            event,
            transition,
            decision,
            configuration,
        )

    return DigitalTwinState(
        profile=current_state.profile,
        engagement=engagement,
        clinical_relevant=clinical,
        state_version=current_state.state_version + 1,
        updated_at=applied_at,
        last_transition_id=transition.transition_id,
    )
