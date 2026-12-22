"""Shared outbound governance conditions for B1 and P1."""

from __future__ import annotations

from sa_dtag.governance.context import GovernanceEvaluationContext

from sa_dtag.governance.evaluator import PredicateResult

from sa_dtag.governance.registry_resolution import (
    RegistryResolution,
    ResolutionStatus,
)

from sa_dtag.schemas.authority import (
    AuthorizationStatus,
    OperationAction,
    SourceCapability,
    SourceRole,
    SourceStatus,
)

from sa_dtag.schemas.common import Direction, TruthValue

from sa_dtag.schemas.governance import (
    PolicyDirection,
    PolicyRule,
)

from sa_dtag.schemas.requests import RecommendationCandidate


class OutboundConditionError(RuntimeError):
    """Invalid outbound governance condition invocation."""


def _result(
    truth: TruthValue,
    *resolutions: RegistryResolution,
) -> PredicateResult:

    return PredicateResult(
        truth=truth,
        supporting_refs=tuple(
            resolution.binding
            for resolution in resolutions
            if resolution.binding is not None
        ),
    )


def _candidate(
    context: GovernanceEvaluationContext,
) -> RecommendationCandidate:

    if not isinstance(
        context.request,
        RecommendationCandidate,
    ):

        raise OutboundConditionError(
            "An outbound condition requires a recommendation candidate."
        )

    return context.request


def _activity_definition(
    context: GovernanceEvaluationContext,
):

    candidate = _candidate(context)

    domain = context.configuration.domain

    if candidate.activity.catalogue_version != domain.catalogue_version:

        return None

    return next(
        (
            activity

            for activity in domain.activities

            if activity.activity_id == candidate.activity.activity_id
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


def restricted_activity(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """Determine authorization applicability from the catalogue."""

    activity = _activity_definition(context)

    if activity is None:

        return _result(TruthValue.UNKNOWN)

    if activity.requires_authorization:

        return _result(TruthValue.TRUE)

    return _result(TruthValue.FALSE)


def activity_eligible(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-OUT-001: configured engagement activity eligibility."""

    candidate = _candidate(context)

    if candidate.action != OperationAction.DELIVER_ACTIVITY:

        return _result(TruthValue.FALSE)

    activity = _activity_definition(context)

    if activity is None:

        return _result(TruthValue.FALSE)

    # An eligible activity identifier must not be used
    # to deliver arbitrary or unconfigured content.

    if candidate.activity.message != activity.message:

        return _result(TruthValue.FALSE)

    return _result(TruthValue.TRUE)


def participation_prohibited(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-OUT-002: participation preferences and explicit opt-out."""

    candidate = _candidate(context)

    if context.state is None:

        return _result(TruthValue.UNKNOWN)

    profile = context.state.profile

    if not profile.participation_enabled:

        return _result(TruthValue.TRUE)

    if (
        candidate.activity.activity_id
        in profile.opted_out_activity_ids
    ):

        return _result(TruthValue.TRUE)

    # Preferred activities influence personalization ranking.
    # Absence from the preferred list is not an opt-out.

    return _result(TruthValue.FALSE)


def outbound_authorization_valid(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-OUT-003: independently established outbound authority."""

    candidate = _candidate(context)

    resolution = context.registries.authorization(
        candidate.claims.authorization_id
    )

    if resolution.status != ResolutionStatus.FOUND:

        return _result(
            TruthValue.UNKNOWN,
            resolution,
        )

    authorization = resolution.record

    now = context.evaluated_at

    scope = authorization.scope

    if (
        authorization.status != AuthorizationStatus.ACTIVE

        or authorization.issued_at > now

        or not (
            authorization.valid_from
            <= now
            < authorization.expires_at
        )

        or authorization.subject_source_id != candidate.source_id

        or scope.direction != Direction.OUTBOUND

        or scope.patient_id != candidate.patient_id

        or scope.domain_id != candidate.domain_id

        or scope.action != OperationAction.DELIVER_ACTIVITY

        or scope.activity_id != candidate.activity.activity_id
    ):

        return _result(
            TruthValue.FALSE,
            resolution,
        )

    issuer_resolution = context.registries.source(
        authorization.issuer_source_id
    )

    if issuer_resolution.status != ResolutionStatus.FOUND:

        return _result(
            TruthValue.UNKNOWN,
            resolution,
            issuer_resolution,
        )

    issuer = issuer_resolution.record

    if (
        issuer.status != SourceStatus.ACTIVE

        or issuer.role != SourceRole.HEALTHCARE_AUTHORITY

        or SourceCapability.ISSUE_AUTHORIZATION
        not in issuer.capabilities

        or not _source_context_matches(issuer, context)

        or issuer.registered_at > authorization.issued_at
    ):

        return _result(
            TruthValue.FALSE,
            resolution,
            issuer_resolution,
        )

    return _result(
        TruthValue.TRUE,
        resolution,
        issuer_resolution,
    )


def explicit_restriction_applies(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-OUT-004: explicit restrictions and unresolved applicability."""

    candidate = _candidate(context)

    if context.state is None:

        return _result(TruthValue.UNKNOWN)

    clinical = context.state.clinical_relevant

    for permission in clinical.permissions:

        if (
            permission.activity_id == candidate.activity.activity_id

            and permission.status == "REVOKED"
        ):

            return _result(TruthValue.TRUE)

    # The current reference schema does not establish
    # an activity-specific restriction applicability mapping.
    #
    # An unresolved restriction must not be ignored.

    if clinical.restrictions:

        return _result(TruthValue.UNKNOWN)

    return _result(TruthValue.FALSE)


def recommendation_information_complete(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-OUT-005: availability of current recommendation context."""

    candidate = _candidate(context)

    state = context.state

    if state is None:

        return _result(TruthValue.UNKNOWN)

    # A candidate generated for another state version
    # must be reevaluated rather than silently approved.

    if candidate.expected_state_version != state.state_version:

        return _result(TruthValue.FALSE)

    # The bound state snapshot must have existed when
    # the recommendation candidate was generated.

    if state.updated_at > candidate.created_at:

        return _result(TruthValue.FALSE)

    return _result(TruthValue.TRUE)


def outbound_source_valid(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-OUT-005: registered recommendation-source validation."""

    candidate = _candidate(context)

    resolution = context.registries.source(
        candidate.source_id
    )

    if resolution.status != ResolutionStatus.FOUND:

        return _result(
            TruthValue.UNKNOWN,
            resolution,
        )

    source = resolution.record

    if (
        source.status != SourceStatus.ACTIVE

        or source.role != SourceRole.PERSONALIZATION_SERVICE

        or SourceCapability.GENERATE_CANDIDATE
        not in source.capabilities

        or OperationAction.DELIVER_ACTIVITY
        not in source.allowed_actions

        or not _source_context_matches(source, context)

        or source.registered_at > candidate.created_at
    ):

        return _result(
            TruthValue.FALSE,
            resolution,
        )

    return _result(
        TruthValue.TRUE,
        resolution,
    )


def recommendation_time_order_valid(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-OUT-006: recommendation timestamp ordering."""

    candidate = _candidate(context)

    if candidate.created_at > context.evaluated_at:

        return _result(TruthValue.FALSE)

    return _result(TruthValue.TRUE)


def recommendation_fresh(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-OUT-006: configured recommendation freshness."""

    candidate = _candidate(context)

    parameters = {
        parameter.name: parameter.value

        for parameter in rule.parameters
    }

    maximum_age = parameters.get(
        "candidate_max_age_seconds"
    )

    if type(maximum_age) is not int or maximum_age <= 0:

        raise OutboundConditionError(
            "Invalid candidate_max_age_seconds parameter."
        )

    age = (
        context.evaluated_at
        - candidate.created_at
    ).total_seconds()

    if 0 <= age < maximum_age:

        return _result(TruthValue.TRUE)

    return _result(TruthValue.FALSE)


OUTBOUND_CONDITIONS = {
    "activity_eligible":
        activity_eligible,

    "participation_prohibited":
        participation_prohibited,

    "outbound_authorization_valid":
        outbound_authorization_valid,

    "explicit_restriction_applies":
        explicit_restriction_applies,

    "recommendation_information_complete":
        recommendation_information_complete,

    "outbound_source_valid":
        outbound_source_valid,

    "recommendation_time_order_valid":
        recommendation_time_order_valid,

    "recommendation_fresh":
        recommendation_fresh,
}


OUTBOUND_CONDITION_KEYS = frozenset(
    OUTBOUND_CONDITIONS
)

OUTBOUND_APPLICABILITY_KEYS = frozenset(
    (
        "always",
        "restricted_activity",
    )
)


def evaluate_outbound_condition(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """Dispatch an executable outbound condition."""

    _candidate(context)

    if rule.direction != PolicyDirection.OUTBOUND:

        raise OutboundConditionError(
            "The supplied rule is not an outbound policy rule."
        )

    condition = OUTBOUND_CONDITIONS.get(
        rule.condition_key
    )

    if condition is None:

        raise OutboundConditionError(
            f"Unregistered outbound condition: {rule.condition_key}"
        )

    return condition(
        context,
        rule,
    )


def evaluate_outbound_applicability(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """Resolve outbound policy applicability."""

    _candidate(context)

    if rule.direction != PolicyDirection.OUTBOUND:

        raise OutboundConditionError(
            "The supplied rule is not an outbound policy rule."
        )

    if rule.applicability_key == "always":

        return _result(TruthValue.TRUE)

    if rule.applicability_key == "restricted_activity":

        return restricted_activity(
            context,
            rule,
        )

    raise OutboundConditionError(
        f"Unregistered applicability: {rule.applicability_key}"
    )
