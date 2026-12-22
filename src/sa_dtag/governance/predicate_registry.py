"""Unified predicate dispatch and complete governance evaluation."""

from __future__ import annotations

from collections import Counter

from sa_dtag.governance.conditions.common import (
    COMMON_CONDITION_KEYS,
    evaluate_common_condition,
)

from sa_dtag.governance.conditions.outbound import (
    OUTBOUND_CONDITION_KEYS,
    evaluate_outbound_applicability,
    evaluate_outbound_condition,
)

from sa_dtag.governance.conditions.inbound_shared import (
    SHARED_INBOUND_CONDITION_KEYS,
    evaluate_shared_inbound_applicability,
    evaluate_shared_inbound_condition,
)

from sa_dtag.governance.conditions.inbound_enhanced import (
    ENHANCED_INBOUND_CONDITION_KEYS,
    evaluate_enhanced_inbound_condition,
)

from sa_dtag.governance.context import GovernanceEvaluationContext

from sa_dtag.governance.evaluator import (
    PolicyResolution,
    PredicateResult,
    evaluate_policy_set,
)

from sa_dtag.schemas.common import TruthValue

from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    PolicyDirection,
    PolicyRule,
    PolicySet,
)


class PredicateRegistryError(RuntimeError):
    """Predicate registration or governance dispatch failure."""


def expected_condition_inventory(
    variant: ExperimentalVariant,
):

    inbound = set(
        SHARED_INBOUND_CONDITION_KEYS
    )

    if variant == ExperimentalVariant.P1:

        inbound.update(
            ENHANCED_INBOUND_CONDITION_KEYS
        )

    elif variant != ExperimentalVariant.B1:

        raise PredicateRegistryError(
            "Unsupported experimental variant."
        )

    return {
        PolicyDirection.COMMON:
            set(COMMON_CONDITION_KEYS),

        PolicyDirection.OUTBOUND:
            set(OUTBOUND_CONDITION_KEYS),

        PolicyDirection.INBOUND:
            inbound,
    }


def expected_applicability_key(
    rule: PolicyRule,
) -> str:

    if rule.direction == PolicyDirection.COMMON:

        return "always"

    if rule.direction == PolicyDirection.OUTBOUND:

        if rule.condition_key == "outbound_authorization_valid":

            return "restricted_activity"

        return "always"

    if rule.direction == PolicyDirection.INBOUND:

        if (
            rule.condition_key == "basic_authorization_valid"

            or rule.condition_key in ENHANCED_INBOUND_CONDITION_KEYS
        ):

            return "restricted_feedback"

        return "always"

    raise PredicateRegistryError(
        "Unsupported policy direction."
    )


def validate_policy_coverage(
    policy_set: PolicySet,
) -> None:
    """
    Verify that every configured rule has a registered predicate.

    Policy configuration authenticity remains the responsibility
    of the controlled policy loader and provider.
    """

    if not isinstance(policy_set, PolicySet):

        raise PredicateRegistryError(
            "Invalid policy set."
        )

    expected = expected_condition_inventory(
        policy_set.variant
    )

    counts = Counter()

    rule_ids = set()

    for rule in policy_set.rules:

        if rule.rule_id in rule_ids:

            raise PredicateRegistryError(
                f"Duplicate rule: {rule.rule_id}"
            )

        rule_ids.add(rule.rule_id)

        direction_conditions = expected.get(
            rule.direction
        )

        if (
            direction_conditions is None

            or rule.condition_key
            not in direction_conditions
        ):

            raise PredicateRegistryError(
                f"Unregistered condition for variant and direction: "
                f"{rule.condition_key}"
            )

        if (
            rule.applicability_key
            != expected_applicability_key(rule)
        ):

            raise PredicateRegistryError(
                f"Unexpected applicability for rule: "
                f"{rule.rule_id}"
            )

        counts[
            (
                rule.direction,
                rule.condition_key,
            )
        ] += 1

    expected_counts = Counter()

    for direction, keys in expected.items():

        for key in keys:

            expected_counts[(direction, key)] = (
                2

                if key in {
                    "activity_eligible",
                    "transition_eligible",
                }

                else 1
            )

    if counts != expected_counts:

        missing = expected_counts - counts

        unexpected = counts - expected_counts

        raise PredicateRegistryError(
            f"Incomplete or invalid predicate inventory. "
            f"Missing={dict(missing)}; "
            f"Unexpected={dict(unexpected)}"
        )


class PredicateRegistry:
    """Context-scoped dispatch for common and variant-specific rules."""

    def __init__(
        self,
        context: GovernanceEvaluationContext,
    ) -> None:

        validate_policy_coverage(
            context.policy_set
        )

        self.context = context

    def _validate_rule(
        self,
        rule: PolicyRule,
    ) -> None:

        if rule not in self.context.policy_set.rules:

            raise PredicateRegistryError(
                "Rule is not part of the current policy set."
            )

        if (
            rule.direction != PolicyDirection.COMMON

            and rule.direction.value
            != self.context.direction.value
        ):

            raise PredicateRegistryError(
                "Rule direction does not match the current request."
            )

    def resolve_applicability(
        self,
        rule: PolicyRule,
    ) -> PredicateResult:

        self._validate_rule(rule)

        if rule.direction == PolicyDirection.COMMON:

            return PredicateResult(
                truth=TruthValue.TRUE
            )

        if rule.direction == PolicyDirection.OUTBOUND:

            return evaluate_outbound_applicability(
                self.context,
                rule,
            )

        if rule.direction == PolicyDirection.INBOUND:

            return evaluate_shared_inbound_applicability(
                self.context,
                rule,
            )

        raise PredicateRegistryError(
            "Unsupported applicability direction."
        )

    def resolve_condition(
        self,
        rule: PolicyRule,
    ) -> PredicateResult:

        self._validate_rule(rule)

        if rule.direction == PolicyDirection.COMMON:

            return evaluate_common_condition(
                self.context,
                rule,
            )

        if rule.direction == PolicyDirection.OUTBOUND:

            return evaluate_outbound_condition(
                self.context,
                rule,
            )

        if rule.direction == PolicyDirection.INBOUND:

            if (
                rule.condition_key
                in SHARED_INBOUND_CONDITION_KEYS
            ):

                return evaluate_shared_inbound_condition(
                    self.context,
                    rule,
                )

            if (
                rule.condition_key
                in ENHANCED_INBOUND_CONDITION_KEYS
            ):

                return evaluate_enhanced_inbound_condition(
                    self.context,
                    rule,
                )

        raise PredicateRegistryError(
            f"No predicate registered for {rule.condition_key}."
        )


def evaluate_governance_context(
    context: GovernanceEvaluationContext,
) -> PolicyResolution:
    """
    Evaluate a complete policy set against one request context.

    This function does not register a decision, deliver an
    activity or commit a digital twin state transition.
    """

    if context.registries.bindings():

        raise PredicateRegistryError(
            "Complete evaluation requires a fresh registry scope."
        )

    registry = PredicateRegistry(context)

    resolution = evaluate_policy_set(
        policy_set=context.policy_set,

        direction=context.direction,

        domain_id=context.domain_id,

        actions=context.operation_actions,

        applicability_resolver=registry.resolve_applicability,

        condition_resolver=registry.resolve_condition,
    )

    # Every retrieved registry record must be accounted for
    # in the resulting governance trace.

    if (
        resolution.registry_bindings
        != context.registries.bindings()
    ):

        raise PredicateRegistryError(
            "Governance trace does not account for all "
            "resolved registry records."
        )

    return resolution
