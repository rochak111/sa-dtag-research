"""Shared three-valued policy evaluation and outcome resolution."""

from dataclasses import dataclass

from sa_dtag.schemas.authority import OperationAction

from sa_dtag.schemas.common import (
    BaseContract,
    Direction,
    InboundDecision,
    OutboundDecision,
    PolicyEffect,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    NonAuthorizingOutcome,
    PolicyDirection,
    PolicyEvaluationRecord,
    PolicyRule,
    PolicySet,
    RegistryBinding,
)


class PolicyEvaluationError(RuntimeError):

    """A policy evaluation cannot be completed consistently."""


class PredicateResult(BaseContract):

    truth: TruthValue

    supporting_refs: tuple[RegistryBinding, ...] = ()


@dataclass(frozen=True)
class PolicyResolution:

    direction: Direction

    outcome: OutboundDecision | InboundDecision

    reason_codes: tuple[str, ...]

    policy_evaluations: tuple[PolicyEvaluationRecord, ...]

    registry_bindings: tuple[RegistryBinding, ...]


def merge_registry_bindings(*groups):

    references = {}

    for group in groups:

        for reference in group:

            key = (
                reference.registry.value,
                reference.record_id,
            )

            existing = references.get(key)

            if existing is not None and existing != reference:

                raise PolicyEvaluationError(
                    f"Conflicting registry bindings: {key}"
                )

            references[key] = reference

    return tuple(
        references[key]
        for key in sorted(references)
    )


def validate_predicate_result(result):

    if not isinstance(result, PredicateResult):

        raise PolicyEvaluationError(
            "Predicate must return PredicateResult"
        )

    return PredicateResult.model_validate(
        result.model_dump(mode="json")
    )


def evaluate_rule(
    rule: PolicyRule,
    applicability: PredicateResult,
    condition: PredicateResult | None = None,
) -> PolicyEvaluationRecord:
    """
    Interpret a single rule under three-valued semantics.

    Conditions may only be evaluated when applicability is TRUE.
    """

    rule = PolicyRule.model_validate(
        rule.model_dump(mode="json")
    )

    applicability = validate_predicate_result(
        applicability
    )

    blocking = None

    condition_value = None

    references = applicability.supporting_refs

    if applicability.truth == TruthValue.FALSE:

        if condition is not None:

            raise PolicyEvaluationError(
                "Non-applicable rule cannot have a condition result"
            )

    elif applicability.truth == TruthValue.UNKNOWN:

        if condition is not None:

            raise PolicyEvaluationError(
                "Unknown applicability cannot have a condition result"
            )

        if rule.mandatory_applicability:

            blocking = rule.unknown_outcome

    else:

        if condition is None:

            raise PolicyEvaluationError(
                "Applicable rule requires a condition result"
            )

        condition = validate_predicate_result(
            condition
        )

        condition_value = condition.truth

        references = merge_registry_bindings(
            applicability.supporting_refs,
            condition.supporting_refs,
        )

        if condition.truth == TruthValue.UNKNOWN:

            blocking = rule.unknown_outcome

        elif rule.effect == PolicyEffect.PROHIBIT:

            if condition.truth == TruthValue.TRUE:

                blocking = NonAuthorizingOutcome.REJECT

        elif rule.effect == PolicyEffect.REQUIRE:

            if condition.truth == TruthValue.FALSE:

                blocking = rule.failure_outcome

        elif rule.effect == PolicyEffect.PERMIT:

            # A TRUE permission establishes permission.
            # A FALSE permission establishes no permission.
            # Neither directly removes another rule's blocker.

            pass

        else:

            raise PolicyEvaluationError(
                "Unsupported policy effect"
            )

    return PolicyEvaluationRecord(
        rule_id=rule.rule_id,
        policy_id=rule.policy_id,
        policy_version=rule.policy_version,
        effect=rule.effect,
        applicability=applicability.truth,
        condition_result=condition_value,
        blocking_outcome=blocking,
        reason_code=rule.reason_code,
        supporting_refs=merge_registry_bindings(
            references
        ),
    )


def resolve_policy_evaluations(
    direction: Direction,
    evaluations,
) -> PolicyResolution:
    """
    Resolve individual evaluation records into a governance outcome.

    Permission cannot override a blocking outcome.
    """

    direction = Direction(direction)

    evaluations = tuple(
        PolicyEvaluationRecord.model_validate(
            record.model_dump(mode="json")
        )
        for record in evaluations
    )

    rule_ids = [
        record.rule_id
        for record in evaluations
    ]

    if len(rule_ids) != len(set(rule_ids)):

        raise PolicyEvaluationError(
            "Duplicate policy evaluation records"
        )

    if not evaluations:

        raise PolicyEvaluationError(
            "No policy evaluation records available"
        )

    for record in evaluations:

        if record.applicability == TruthValue.FALSE:

            if record.blocking_outcome is not None:

                raise PolicyEvaluationError(
                    "Non-applicable rule produced a blocker"
                )

        if record.applicability == TruthValue.TRUE:

            mandatory_failure = (
                record.effect == PolicyEffect.REQUIRE
                and record.condition_result != TruthValue.TRUE
            )

            unresolved_condition = (
                record.condition_result == TruthValue.UNKNOWN
            )

            if (
                mandatory_failure
                or unresolved_condition
            ) and record.blocking_outcome is None:

                raise PolicyEvaluationError(
                    "Unresolved requirement lacks blocking outcome"
                )

            if (
                record.effect == PolicyEffect.PROHIBIT
                and record.condition_result == TruthValue.TRUE
                and record.blocking_outcome
                != NonAuthorizingOutcome.REJECT
            ):

                raise PolicyEvaluationError(
                    "Applicable prohibition must reject"
                )

        if (
            direction == Direction.OUTBOUND
            and record.blocking_outcome
            == NonAuthorizingOutcome.QUARANTINE
        ):

            raise PolicyEvaluationError(
                "Quarantine is not a valid outbound outcome"
            )

    blockers = {
        record.blocking_outcome
        for record in evaluations
        if record.blocking_outcome is not None
    }

    permissions = tuple(
        record
        for record in evaluations
        if record.effect == PolicyEffect.PERMIT
        and record.applicability == TruthValue.TRUE
        and record.condition_result == TruthValue.TRUE
        and record.blocking_outcome is None
    )

    references = merge_registry_bindings(
        *(
            record.supporting_refs
            for record in evaluations
        )
    )

    reasons = tuple(
        sorted({
            record.reason_code
            for record in evaluations
            if record.blocking_outcome is not None
        })
    )

    if direction == Direction.OUTBOUND:

        if NonAuthorizingOutcome.REJECT in blockers:

            outcome = OutboundDecision.REJECT

        elif NonAuthorizingOutcome.DEFER in blockers:

            outcome = OutboundDecision.DEFER

        elif permissions:

            outcome = OutboundDecision.APPROVE

        else:

            outcome = OutboundDecision.REJECT

    else:

        if NonAuthorizingOutcome.REJECT in blockers:

            outcome = InboundDecision.REJECT

        elif NonAuthorizingOutcome.QUARANTINE in blockers:

            outcome = InboundDecision.QUARANTINE

        elif NonAuthorizingOutcome.DEFER in blockers:

            outcome = InboundDecision.DEFER

        elif permissions:

            outcome = InboundDecision.AUTHORIZE_UPDATE

        else:

            outcome = InboundDecision.REJECT

    if not reasons:

        if permissions:

            reasons = tuple(
                sorted({
                    record.reason_code
                    for record in permissions
                })
            )

        else:

            reasons = ("NO_EXPLICIT_PERMISSION",)

    return PolicyResolution(
        direction=direction,
        outcome=outcome,
        reason_codes=reasons,
        policy_evaluations=evaluations,
        registry_bindings=references,
    )


def evaluate_policy_set(
    policy_set: PolicySet,
    direction: Direction,
    domain_id: str,
    actions: tuple[OperationAction, ...],
    applicability_resolver,
    condition_resolver,
) -> PolicyResolution:
    """
    Evaluate direction-specific and common rules.

    Predicate resolvers are supplied by the governance context layer.
    Unexpected predicate errors terminate evaluation.
    """

    policy_set = PolicySet.model_validate(
        policy_set.model_dump(mode="json")
    )

    direction = Direction(direction)

    actions = tuple(
        OperationAction(action)
        for action in actions
    )

    if not actions:

        raise PolicyEvaluationError(
            "At least one requested operation is required"
        )

    if direction == Direction.OUTBOUND:

        if set(actions) != {
            OperationAction.DELIVER_ACTIVITY
        }:

            raise PolicyEvaluationError(
                "Invalid outbound operation set"
            )

        policy_direction = PolicyDirection.OUTBOUND

    else:

        if OperationAction.DELIVER_ACTIVITY in actions:

            raise PolicyEvaluationError(
                "Invalid inbound operation set"
            )

        policy_direction = PolicyDirection.INBOUND

    evaluations = []

    for rule in policy_set.rules:

        if rule.direction not in (
            policy_direction,
            PolicyDirection.COMMON,
        ):

            continue

        outside_scope = (
            (
                rule.domain_id is not None
                and rule.domain_id != domain_id
            )
            or (
                rule.action is not None
                and rule.action not in actions
            )
        )

        try:

            if outside_scope:

                applicability = PredicateResult(
                    truth=TruthValue.FALSE
                )

            else:

                applicability = validate_predicate_result(
                    applicability_resolver(rule)
                )

            condition = None

            if applicability.truth == TruthValue.TRUE:

                condition = validate_predicate_result(
                    condition_resolver(rule)
                )

            evaluations.append(
                evaluate_rule(
                    rule,
                    applicability,
                    condition,
                )
            )

        except Exception as exc:

            raise PolicyEvaluationError(
                f"Policy evaluation failed: "
                f"{rule.rule_id}: {exc}"
            ) from exc

    return resolve_policy_evaluations(
        direction,
        evaluations,
    )
