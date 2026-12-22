"""Shared inbound governance conditions for B1 and P1."""

from __future__ import annotations

from sa_dtag.digital_twin.state_application import (
    StateApplicationError,
    apply_engagement,
    enum_value,
    find_activity,
    validate_operation_templates,
)

from sa_dtag.governance.context import GovernanceEvaluationContext

from sa_dtag.governance.evaluator import PredicateResult

from sa_dtag.governance.registry_resolution import (
    RegistryResolution,
    ResolutionStatus,
)

from sa_dtag.schemas.authority import (
    AuthorizationStatus,
    SourceCapability,
    SourceRole,
    SourceStatus,
)

from sa_dtag.schemas.common import (
    Direction,
    StateCategory,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    PolicyDirection,
    PolicyRule,
)

from sa_dtag.schemas.requests import (
    ObservationValue,
    PermissionValue,
    RestrictionValue,
    StateTransition,
)


ENGAGEMENT_FEEDBACK_KINDS = frozenset(
    (
        "ACTIVITY_COMPLETION",
        "SELF_REPORTED_COMPLETION",
    )
)

RESTRICTED_FEEDBACK_KINDS = frozenset(
    (
        "OBSERVATION_REPORTED",
        "PERMISSION_CHANGE_REQUEST",
        "RESTRICTION_CHANGE_REQUEST",
    )
)


class SharedInboundConditionError(RuntimeError):
    """Invalid shared inbound governance condition invocation."""


def _result(
    truth: TruthValue,
    *resolutions: RegistryResolution,
) -> PredicateResult:

    references = {}

    for resolution in resolutions:

        binding = resolution.binding

        if binding is not None:

            key = (
                binding.registry.value,
                binding.record_id,
            )

            references[key] = binding

    return PredicateResult(
        truth=truth,
        supporting_refs=tuple(
            references[key]
            for key in sorted(references)
        ),
    )


def _transition(
    context: GovernanceEvaluationContext,
) -> StateTransition:

    if not isinstance(
        context.request,
        StateTransition,
    ):

        raise SharedInboundConditionError(
            "An inbound condition requires a state transition."
        )

    return context.request


def feedback_definition(
    context: GovernanceEvaluationContext,
):

    _transition(context)

    if context.event is None:

        return None

    kind = enum_value(context.event.kind)

    return next(
        (
            definition

            for definition
            in context.configuration.feedback_catalogue.definitions

            if enum_value(definition.kind) == kind
        ),
        None,
    )


def _source_context_matches(
    source,
    context: GovernanceEvaluationContext,
) -> bool:

    return any(
        item.patient_id == context.patient_id

        and item.domain_id == context.domain_id

        for item in source.contexts
    )


def restricted_feedback(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """Determine whether basic authorization is mandatory."""

    definition = feedback_definition(context)

    if definition is None:

        return _result(TruthValue.UNKNOWN)

    if definition.requires_basic_authorization:

        return _result(TruthValue.TRUE)

    return _result(TruthValue.FALSE)


def _restricted_operation_eligible(
    context: GovernanceEvaluationContext,
) -> TruthValue:
    """
    Check restricted operation structure and event correspondence.

    Authorization and evidence authenticity are evaluated separately.
    """

    transition = _transition(context)

    event = context.event

    if event is None:

        return TruthValue.UNKNOWN

    if len(transition.operations) != 1:

        return TruthValue.FALSE

    operation = transition.operations[0]

    if operation.target.category != StateCategory.CLINICAL_RELEVANT:

        return TruthValue.FALSE

    kind = enum_value(event.kind)

    state = context.state

    if kind == "OBSERVATION_REPORTED":

        if not (
            operation.target.attribute == "observations"

            and enum_value(operation.action) == "APPEND"

            and isinstance(
                operation.value,
                ObservationValue,
            )
        ):

            return TruthValue.FALSE

        observation_id = event.payload.observation_id

        if not (
            operation.target.resource_id == observation_id

            and operation.value.observation_id == observation_id

            and operation.value.observed_at == event.occurred_at
        ):

            return TruthValue.FALSE

        if state is None:

            return TruthValue.UNKNOWN

        if any(
            reference.observation_id == observation_id

            or (
                reference.event_id == event.event_id

                and reference.source_id == event.source_id
            )

            for reference in state.clinical_relevant.observations
        ):

            return TruthValue.FALSE

        return TruthValue.TRUE

    if kind == "PERMISSION_CHANGE_REQUEST":

        if not (
            operation.target.attribute == "permissions"

            and enum_value(operation.action) == "UPSERT"

            and isinstance(
                operation.value,
                PermissionValue,
            )
        ):

            return TruthValue.FALSE

        value = operation.value

        if not (
            operation.target.resource_id == event.payload.permission_id

            and value.permission_id == event.payload.permission_id

            and value.activity_id == event.payload.activity_id

            and value.status == event.payload.requested_status
        ):

            return TruthValue.FALSE

        try:

            find_activity(
                context.configuration,
                value.activity_id,
            )

        except StateApplicationError:

            return TruthValue.FALSE

        if state is None:

            return TruthValue.UNKNOWN

        if any(
            reference.permission_id == value.permission_id

            and reference.activity_id != value.activity_id

            for reference in state.clinical_relevant.permissions
        ):

            return TruthValue.FALSE

        return TruthValue.TRUE

    if kind == "RESTRICTION_CHANGE_REQUEST":

        if not (
            operation.target.attribute == "restrictions"

            and enum_value(operation.action) == "UPSERT"

            and isinstance(
                operation.value,
                RestrictionValue,
            )

            and operation.target.resource_id
            == event.payload.restriction_id

            and operation.value.restriction_id
            == event.payload.restriction_id
        ):

            return TruthValue.FALSE

        if state is None:

            return TruthValue.UNKNOWN

        return TruthValue.TRUE

    return TruthValue.FALSE


def transition_eligible(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-IN-001: configured state-transition eligibility."""

    transition = _transition(context)

    event = context.event

    if event is None:

        return _result(TruthValue.UNKNOWN)

    if feedback_definition(context) is None:

        return _result(TruthValue.FALSE)

    try:

        validate_operation_templates(
            context.configuration,
            event,
            transition,
        )

    except StateApplicationError:

        return _result(TruthValue.FALSE)

    kind = enum_value(event.kind)

    if kind in ENGAGEMENT_FEEDBACK_KINDS:

        if context.state is None:

            return _result(TruthValue.UNKNOWN)

        try:

            # Reuse the existing pure engagement validator.
            # The resulting snapshot is discarded.
            # No state is persisted or modified.

            apply_engagement(
                context.state,
                event,
                transition,
                context.configuration,
            )

        except StateApplicationError:

            return _result(TruthValue.FALSE)

        return _result(TruthValue.TRUE)

    if kind in RESTRICTED_FEEDBACK_KINDS:

        return _result(
            _restricted_operation_eligible(context)
        )

    return _result(TruthValue.FALSE)


def inbound_source_valid(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-IN-002: basic registered source provenance."""

    transition = _transition(context)

    event = context.event

    definition = feedback_definition(context)

    if event is None or definition is None:

        return _result(TruthValue.UNKNOWN)

    resolution = context.registries.source(
        transition.source_id
    )

    if resolution.status != ResolutionStatus.FOUND:

        return _result(
            TruthValue.UNKNOWN,
            resolution,
        )

    source = resolution.record

    allowed_actions = {
        enum_value(action)
        for action in source.allowed_actions
    }

    allowed_feedback = {
        enum_value(kind)
        for kind in source.allowed_feedback_kinds
    }

    allowed_roles = {
        enum_value(role)
        for role in definition.allowed_source_roles
    }

    if (
        source.status != SourceStatus.ACTIVE

        or SourceCapability.SUBMIT_FEEDBACK
        not in source.capabilities

        or enum_value(source.role) not in allowed_roles

        or enum_value(event.kind) not in allowed_feedback

        or not _source_context_matches(source, context)

        or source.registered_at > event.occurred_at

        or any(
            enum_value(operation.action) not in allowed_actions

            for operation in transition.operations
        )
    ):

        return _result(
            TruthValue.FALSE,
            resolution,
        )

    return _result(
        TruthValue.TRUE,
        resolution,
    )


def feedback_time_order_valid(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-IN-004: shared timestamp ordering, not enhanced freshness."""

    transition = _transition(context)

    event = context.event

    if event is None:

        return _result(TruthValue.UNKNOWN)

    if not (
        event.occurred_at

        <= event.received_at

        <= transition.requested_at

        <= context.evaluated_at
    ):

        return _result(TruthValue.FALSE)

    if (
        context.state is not None

        and context.state.updated_at > context.evaluated_at
    ):

        return _result(TruthValue.FALSE)

    return _result(TruthValue.TRUE)


def basic_authorization_valid(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """
    POL-IN-005: shared basic authorization.

    Exact target, value and evidence scope validation are
    deliberately reserved for the enhanced P1 condition.
    """

    transition = _transition(context)

    resolutions = []

    unresolved = False

    invalid = False

    restricted_operations = [
        operation

        for operation in transition.operations

        if operation.target.category
        == StateCategory.CLINICAL_RELEVANT
    ]

    if not restricted_operations:

        return _result(TruthValue.FALSE)

    for operation in restricted_operations:

        authorization_resolution = (
            context.registries.authorization(
                operation.claims.authorization_id
            )
        )

        resolutions.append(
            authorization_resolution
        )

        if (
            authorization_resolution.status
            != ResolutionStatus.FOUND
        ):

            unresolved = True

            continue

        authorization = authorization_resolution.record

        scope = authorization.scope

        if (
            authorization.status != AuthorizationStatus.ACTIVE

            or authorization.issued_at > context.evaluated_at

            or not (
                authorization.valid_from

                <= context.evaluated_at

                < authorization.expires_at
            )

            or scope.direction != Direction.INBOUND

            or scope.patient_id != transition.patient_id

            or scope.domain_id != transition.domain_id

            or authorization.subject_source_id
            != transition.source_id

            or enum_value(scope.action)
            != enum_value(operation.action)
        ):

            invalid = True

            continue

        issuer_resolution = context.registries.source(
            authorization.issuer_source_id
        )

        resolutions.append(
            issuer_resolution
        )

        if issuer_resolution.status != ResolutionStatus.FOUND:

            unresolved = True

            continue

        issuer = issuer_resolution.record

        if (
            issuer.status != SourceStatus.ACTIVE

            or issuer.role != SourceRole.HEALTHCARE_AUTHORITY

            or SourceCapability.ISSUE_AUTHORIZATION
            not in issuer.capabilities

            or not _source_context_matches(
                issuer,
                context,
            )

            or issuer.registered_at > authorization.issued_at
        ):

            invalid = True

    if invalid:

        return _result(
            TruthValue.FALSE,
            *resolutions,
        )

    if unresolved:

        return _result(
            TruthValue.UNKNOWN,
            *resolutions,
        )

    return _result(
        TruthValue.TRUE,
        *resolutions,
    )


def state_separation_violated(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-IN-006: prohibit cross-category state modifications."""

    transition = _transition(context)

    if any(
        operation.target.category == StateCategory.PROFILE

        for operation in transition.operations
    ):

        return _result(TruthValue.TRUE)

    event = context.event

    if event is None:

        return _result(TruthValue.UNKNOWN)

    kind = enum_value(event.kind)

    if kind in ENGAGEMENT_FEEDBACK_KINDS:

        expected_category = StateCategory.ENGAGEMENT

    elif kind in RESTRICTED_FEEDBACK_KINDS:

        expected_category = StateCategory.CLINICAL_RELEVANT

    else:

        return _result(TruthValue.UNKNOWN)

    if any(
        operation.target.category != expected_category

        for operation in transition.operations
    ):

        return _result(TruthValue.TRUE)

    return _result(TruthValue.FALSE)


def operation_is_new(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-IN-007: new-operation requirement."""

    _transition(context)

    if context.idempotency is None:

        return _result(TruthValue.UNKNOWN)

    status = enum_value(
        context.idempotency.status
    )

    if status == "NEW":

        return _result(TruthValue.TRUE)

    if status in {
        "EXACT_REPLAY",
        "TRANSITION_CONFLICT",
        "EVENT_CONTENT_CONFLICT",
        "EVENT_ALREADY_COMMITTED",
    }:

        return _result(TruthValue.FALSE)

    raise SharedInboundConditionError(
        f"Unsupported idempotency status: {status}"
    )


def state_version_matches(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-IN-008: exact current-state version requirement."""

    transition = _transition(context)

    if context.state is None:

        return _result(TruthValue.UNKNOWN)

    if (
        transition.expected_state_version
        != context.state.state_version
    ):

        return _result(TruthValue.FALSE)

    return _result(TruthValue.TRUE)


def shared_feedback_information_complete(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """
    POL-IN-009: shared structural information requirements.

    Only structural presence is checked.

    Evidence and verification registry records are not resolved
    by this condition.
    """

    transition = _transition(context)

    event = context.event

    definition = feedback_definition(context)

    if event is None or definition is None:

        return _result(TruthValue.UNKNOWN)

    if not transition.operations:

        return _result(TruthValue.FALSE)

    if not definition.requires_basic_authorization:

        return _result(TruthValue.TRUE)

    for operation in transition.operations:

        if operation.claims.authorization_id is None:

            return _result(TruthValue.FALSE)

        if enum_value(event.kind) == "OBSERVATION_REPORTED":

            if (
                operation.claims.evidence_id is None

                or operation.claims.verification_id is None
            ):

                return _result(TruthValue.FALSE)

    return _result(TruthValue.TRUE)


SHARED_INBOUND_CONDITIONS = {
    "transition_eligible":
        transition_eligible,

    "inbound_source_valid":
        inbound_source_valid,

    "feedback_time_order_valid":
        feedback_time_order_valid,

    "basic_authorization_valid":
        basic_authorization_valid,

    "state_separation_violated":
        state_separation_violated,

    "operation_is_new":
        operation_is_new,

    "state_version_matches":
        state_version_matches,

    "shared_feedback_information_complete":
        shared_feedback_information_complete,
}


SHARED_INBOUND_CONDITION_KEYS = frozenset(
    SHARED_INBOUND_CONDITIONS
)

SHARED_INBOUND_APPLICABILITY_KEYS = frozenset(
    (
        "always",
        "restricted_feedback",
    )
)


def evaluate_shared_inbound_condition(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:

    _transition(context)

    if rule.direction != PolicyDirection.INBOUND:

        raise SharedInboundConditionError(
            "The supplied rule is not an inbound rule."
        )

    condition = SHARED_INBOUND_CONDITIONS.get(
        rule.condition_key
    )

    if condition is None:

        raise SharedInboundConditionError(
            f"Unregistered shared inbound condition: "
            f"{rule.condition_key}"
        )

    return condition(
        context,
        rule,
    )


def evaluate_shared_inbound_applicability(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:

    _transition(context)

    if rule.direction != PolicyDirection.INBOUND:

        raise SharedInboundConditionError(
            "The supplied rule is not an inbound rule."
        )

    if rule.applicability_key == "always":

        return _result(TruthValue.TRUE)

    if rule.applicability_key == "restricted_feedback":

        return restricted_feedback(
            context,
            rule,
        )

    raise SharedInboundConditionError(
        f"Unregistered inbound applicability: "
        f"{rule.applicability_key}"
    )
