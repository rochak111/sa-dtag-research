"""Calculate bounded validity for authorizing governance decisions."""

from __future__ import annotations

from datetime import datetime, timedelta

from sa_dtag.governance.conditions.inbound_shared import (
    feedback_definition,
)

from sa_dtag.governance.context import GovernanceEvaluationContext

from sa_dtag.governance.evaluator import PolicyResolution

from sa_dtag.governance.registry_resolution import ResolutionStatus

from sa_dtag.schemas.authority import AuthorizationStatus

from sa_dtag.schemas.common import (
    Direction,
    InboundDecision,
    OutboundDecision,
    StateCategory,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    RegistryKind,
)


class DecisionValidityError(RuntimeError):
    """A valid decision execution interval could not be established."""


def _positive_seconds(
    value,
    label: str,
) -> int:

    if type(value) is not int or value <= 0:

        raise DecisionValidityError(
            f"Invalid validity parameter: {label}"
        )

    return value


def _condition_rule(
    context: GovernanceEvaluationContext,
    condition_key: str,
):

    matching = [
        rule

        for rule in context.policy_set.rules

        if rule.condition_key == condition_key
    ]

    if len(matching) != 1:

        raise DecisionValidityError(
            f"Expected exactly one rule for {condition_key}."
        )

    return matching[0]


def _condition_applicable(
    context: GovernanceEvaluationContext,
    resolution: PolicyResolution,
    condition_key: str,
) -> bool:

    rule = _condition_rule(
        context,
        condition_key,
    )

    evaluations = [
        evaluation

        for evaluation in resolution.policy_evaluations

        if evaluation.rule_id == rule.rule_id
    ]

    if len(evaluations) != 1:

        raise DecisionValidityError(
            f"Required validity evaluation missing: "
            f"{condition_key}"
        )

    evaluation = evaluations[0]

    if evaluation.applicability == TruthValue.FALSE:

        return False

    if (
        evaluation.applicability != TruthValue.TRUE

        or evaluation.condition_result != TruthValue.TRUE

        or evaluation.blocking_outcome is not None
    ):

        raise DecisionValidityError(
            f"Authorizing resolution has an unresolved "
            f"validity condition: {condition_key}"
        )

    return True


def _is_authorizing(
    context: GovernanceEvaluationContext,
    resolution: PolicyResolution,
) -> bool:

    if resolution.direction != context.direction:

        raise DecisionValidityError(
            "Resolution and context directions do not match."
        )

    if context.direction == Direction.OUTBOUND:

        if not isinstance(
            resolution.outcome,
            OutboundDecision,
        ):

            raise DecisionValidityError(
                "Invalid outbound resolution outcome."
            )

        return resolution.outcome == OutboundDecision.APPROVE

    if not isinstance(
        resolution.outcome,
        InboundDecision,
    ):

        raise DecisionValidityError(
            "Invalid inbound resolution outcome."
        )

    return (
        resolution.outcome

        == InboundDecision.AUTHORIZE_UPDATE
    )


def _required_authorization_ids(
    context: GovernanceEvaluationContext,
    resolution: PolicyResolution,
) -> set[str]:

    required = set()

    if context.direction == Direction.OUTBOUND:

        applicable = _condition_applicable(
            context,
            resolution,
            "outbound_authorization_valid",
        )

        if applicable:

            authorization_id = (
                context.request.claims.authorization_id
            )

            if authorization_id is None:

                raise DecisionValidityError(
                    "Required outbound authorization is absent."
                )

            required.add(authorization_id)

        return required

    applicable = _condition_applicable(
        context,
        resolution,
        "basic_authorization_valid",
    )

    if not applicable:

        return required

    for operation in context.request.operations:

        if (
            operation.target.category
            != StateCategory.CLINICAL_RELEVANT
        ):

            continue

        authorization_id = (
            operation.claims.authorization_id
        )

        if authorization_id is None:

            raise DecisionValidityError(
                "Required inbound authorization is absent."
            )

        required.add(authorization_id)

    if not required:

        raise DecisionValidityError(
            "Restricted feedback lacks authorization bindings."
        )

    return required


def _authorization_deadlines(
    context: GovernanceEvaluationContext,
    resolution: PolicyResolution,
    required_ids: set[str],
) -> tuple[datetime, ...]:

    bindings = {
        reference.record_id: reference

        for reference in resolution.registry_bindings

        if reference.registry == RegistryKind.AUTHORIZATION
    }

    if set(bindings) != required_ids:

        raise DecisionValidityError(
            "Authorization bindings do not match "
            "applicable authorization requirements."
        )

    deadlines = []

    for authorization_id in sorted(required_ids):

        resolved = context.registries.authorization(
            authorization_id
        )

        if (
            resolved.status != ResolutionStatus.FOUND

            or resolved.binding != bindings[authorization_id]
        ):

            raise DecisionValidityError(
                f"Authorization binding unavailable: "
                f"{authorization_id}"
            )

        authorization = resolved.record

        if (
            authorization.status != AuthorizationStatus.ACTIVE

            or not (
                authorization.valid_from

                <= context.evaluated_at

                < authorization.expires_at
            )
        ):

            raise DecisionValidityError(
                f"Authorization is not currently valid: "
                f"{authorization_id}"
            )

        deadlines.append(
            authorization.expires_at
        )

    return tuple(deadlines)


def _outbound_freshness_deadline(
    context: GovernanceEvaluationContext,
    resolution: PolicyResolution,
) -> datetime:

    if not _condition_applicable(
        context,
        resolution,
        "recommendation_fresh",
    ):

        raise DecisionValidityError(
            "Outbound freshness must be applicable."
        )

    rule = _condition_rule(
        context,
        "recommendation_fresh",
    )

    parameters = {
        parameter.name: parameter.value

        for parameter in rule.parameters
    }

    maximum_age = _positive_seconds(
        parameters.get(
            "candidate_max_age_seconds"
        ),
        "candidate_max_age_seconds",
    )

    return (
        context.request.created_at

        + timedelta(seconds=maximum_age)
    )


def _enhanced_freshness_deadline(
    context: GovernanceEvaluationContext,
    resolution: PolicyResolution,
    required_authorizations: set[str],
) -> datetime | None:

    # Enhanced freshness must never be imposed on B1.

    if context.variant != ExperimentalVariant.P1:

        return None

    applicable = _condition_applicable(
        context,
        resolution,
        "feedback_evidence_fresh",
    )

    if applicable != bool(required_authorizations):

        raise DecisionValidityError(
            "Enhanced freshness applicability is inconsistent "
            "with restricted feedback."
        )

    if not applicable:

        return None

    definition = feedback_definition(context)

    if definition is None or context.event is None:

        raise DecisionValidityError(
            "Enhanced freshness context is unavailable."
        )

    maximum_age = _positive_seconds(
        definition.enhanced_requirements.max_age_seconds,

        "enhanced_feedback_max_age_seconds",
    )

    return (
        context.event.occurred_at

        + timedelta(seconds=maximum_age)
    )


def calculate_decision_valid_until(
    context: GovernanceEvaluationContext,
    resolution: PolicyResolution,
) -> datetime | None:
    """
    Return the earliest applicable execution deadline.

    The resolution must originate from complete governance
    evaluation within the same transaction-scoped context.

    Non-authorizing outcomes have no validity period.
    """

    if not _is_authorizing(
        context,
        resolution,
    ):

        return None

    if (
        resolution.registry_bindings

        != context.registries.bindings()
    ):

        raise DecisionValidityError(
            "Resolution registry bindings do not match "
            "the current evaluation scope."
        )

    validity_seconds = _positive_seconds(
        context.configuration.domain.decision_validity_seconds,

        "decision_validity_seconds",
    )

    deadlines = [
        context.evaluated_at

        + timedelta(seconds=validity_seconds)
    ]

    required_authorizations = (
        _required_authorization_ids(
            context,
            resolution,
        )
    )

    deadlines.extend(
        _authorization_deadlines(
            context,
            resolution,
            required_authorizations,
        )
    )

    if context.direction == Direction.OUTBOUND:

        deadlines.append(
            _outbound_freshness_deadline(
                context,
                resolution,
            )
        )

    else:

        freshness_deadline = (
            _enhanced_freshness_deadline(
                context,
                resolution,
                required_authorizations,
            )
        )

        if freshness_deadline is not None:

            deadlines.append(
                freshness_deadline
            )

    valid_until = min(deadlines)

    if valid_until <= context.evaluated_at:

        raise DecisionValidityError(
            "No positive decision validity interval remains."
        )

    return valid_until
