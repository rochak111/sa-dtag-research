from itertools import product
from pathlib import Path

import pytest

from sa_dtag.governance.evaluator import (
    PolicyEvaluationError,
    PredicateResult,
    evaluate_policy_set,
    evaluate_rule,
    merge_registry_bindings,
)

from sa_dtag.governance.policy_loader import load_policy_set

from sa_dtag.governance.truth_logic import (
    truth_and,
    truth_not,
    truth_or,
)

from sa_dtag.schemas.authority import OperationAction

from sa_dtag.schemas.common import (
    Direction,
    InboundDecision,
    OutboundDecision,
    PolicyEffect,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    NonAuthorizingOutcome,
    RegistryBinding,
    RegistryKind,
)


ROOT = Path(__file__).resolve().parents[2]

T = TruthValue.TRUE

F = TruthValue.FALSE

U = TruthValue.UNKNOWN


@pytest.fixture
def b1():

    return load_policy_set(ROOT, "B1")


@pytest.fixture
def p1():

    return load_policy_set(ROOT, "P1")


def predicate(value, references=()):

    return PredicateResult(
        truth=value,
        supporting_refs=references,
    )


def find_rule(policy, rule_id):

    return next(
        rule
        for rule in policy.rules
        if rule.rule_id == rule_id
    )


def run_evaluation(
    policy,
    direction=Direction.OUTBOUND,
    overrides=None,
    restricted=False,
    applicability_override=None,
    condition_override=None,
):

    overrides = overrides or {}

    def applicability(rule):

        if applicability_override is not None:

            return applicability_override(rule)

        if rule.applicability_key == "always":

            return predicate(T)

        return predicate(
            T if restricted else F
        )

    def condition(rule):

        if condition_override is not None:

            return condition_override(rule)

        value = overrides.get(
            rule.rule_id,
            (
                F
                if rule.effect == PolicyEffect.PROHIBIT
                else T
            ),
        )

        return predicate(value)

    actions = (
        (OperationAction.DELIVER_ACTIVITY,)
        if direction == Direction.OUTBOUND
        else (OperationAction.APPEND,)
    )

    return evaluate_policy_set(
        policy_set=policy,
        direction=direction,
        domain_id="UC01",
        actions=actions,
        applicability_resolver=applicability,
        condition_resolver=condition,
    )


@pytest.mark.parametrize(
    "left,right,expected_and,expected_or",
    [
        (T, T, T, T),
        (T, F, F, T),
        (T, U, U, T),
        (F, T, F, T),
        (F, F, F, F),
        (F, U, F, U),
        (U, T, U, T),
        (U, F, F, U),
        (U, U, U, U),
    ],
)
def test_truth_tables(
    left,
    right,
    expected_and,
    expected_or,
):

    assert truth_and(left, right) == expected_and

    assert truth_or(left, right) == expected_or


@pytest.mark.parametrize(
    "value,expected",
    [
        (T, F),
        (F, T),
        (U, U),
    ],
)
def test_not_truth_table(value, expected):

    assert truth_not(value) == expected


def test_empty_logic_identity_values():

    assert truth_and() == T

    assert truth_or() == F


def test_ordinary_boolean_rejected():

    with pytest.raises(TypeError):

        truth_and(True, U)


@pytest.mark.parametrize(
    "rule_id,condition,expected_blocker",
    [
        ("R-OUT-001-PERMIT", T, None),
        ("R-OUT-001-PERMIT", F, None),
        (
            "R-OUT-001-PERMIT",
            U,
            NonAuthorizingOutcome.DEFER,
        ),
        (
            "R-OUT-002-PROHIBIT",
            T,
            NonAuthorizingOutcome.REJECT,
        ),
        ("R-OUT-002-PROHIBIT", F, None),
        (
            "R-OUT-002-PROHIBIT",
            U,
            NonAuthorizingOutcome.DEFER,
        ),
        ("R-OUT-001-REQUIRE", T, None),
        (
            "R-OUT-001-REQUIRE",
            F,
            NonAuthorizingOutcome.REJECT,
        ),
        (
            "R-OUT-001-REQUIRE",
            U,
            NonAuthorizingOutcome.DEFER,
        ),
    ],
)
def test_individual_rule_effects(
    b1,
    rule_id,
    condition,
    expected_blocker,
):

    result = evaluate_rule(
        find_rule(b1, rule_id),
        predicate(T),
        predicate(condition),
    )

    assert result.condition_result == condition

    assert result.blocking_outcome == expected_blocker


def test_non_applicable_rule_skipped(b1):

    result = evaluate_rule(
        find_rule(b1, "R-OUT-001-REQUIRE"),
        predicate(F),
    )

    assert result.applicability == F

    assert result.condition_result is None

    assert result.blocking_outcome is None


def test_unknown_mandatory_applicability(b1):

    result = evaluate_rule(
        find_rule(b1, "R-OUT-001-REQUIRE"),
        predicate(U),
    )

    assert result.condition_result is None

    assert result.blocking_outcome == (
        NonAuthorizingOutcome.DEFER
    )


def test_unknown_optional_applicability(b1):

    rule = find_rule(
        b1,
        "R-OUT-001-REQUIRE",
    ).model_copy(
        update={
            "mandatory_applicability": False,
        }
    )

    result = evaluate_rule(
        rule,
        predicate(U),
    )

    assert result.blocking_outcome is None


def test_condition_for_inapplicable_rule_rejected(b1):

    with pytest.raises(PolicyEvaluationError):

        evaluate_rule(
            find_rule(b1, "R-OUT-001-REQUIRE"),
            predicate(F),
            predicate(T),
        )


def test_outbound_approval(b1):

    result = run_evaluation(b1)

    assert result.outcome == OutboundDecision.APPROVE


def test_inbound_authorization(p1):

    result = run_evaluation(
        p1,
        direction=Direction.INBOUND,
    )

    assert result.outcome == (
        InboundDecision.AUTHORIZE_UPDATE
    )


def test_absence_of_explicit_permission(b1):

    result = run_evaluation(
        b1,
        overrides={
            "R-OUT-001-PERMIT": F,
        },
    )

    assert result.outcome == OutboundDecision.REJECT

    assert result.reason_codes == (
        "NO_EXPLICIT_PERMISSION",
    )


def test_prohibition_overrides_permission(b1):

    result = run_evaluation(
        b1,
        overrides={
            "R-OUT-002-PROHIBIT": T,
        },
    )

    assert result.outcome == OutboundDecision.REJECT


def test_unknown_requirement_defers_outbound(b1):

    result = run_evaluation(
        b1,
        overrides={
            "R-OUT-005-COMPLETE": U,
        },
    )

    assert result.outcome == OutboundDecision.DEFER


def test_inbound_quarantine_precedes_defer(p1):

    result = run_evaluation(
        p1,
        direction=Direction.INBOUND,
        restricted=True,
        overrides={
            "R-IN-003-VERIFY": F,
            "R-IN-008-REQUIRE": F,
        },
    )

    assert result.outcome == InboundDecision.QUARANTINE


def test_inbound_reject_precedes_other_blockers(p1):

    result = run_evaluation(
        p1,
        direction=Direction.INBOUND,
        restricted=True,
        overrides={
            "R-IN-006-PROHIBIT": T,
            "R-IN-003-VERIFY": F,
            "R-IN-008-REQUIRE": F,
        },
    )

    assert result.outcome == InboundDecision.REJECT


def test_unknown_permission_does_not_authorize(b1):

    result = run_evaluation(
        b1,
        overrides={
            "R-OUT-001-PERMIT": U,
        },
    )

    assert result.outcome == OutboundDecision.DEFER


def test_direction_and_applicability_filtering(p1):

    result = run_evaluation(
        p1,
        restricted=False,
    )

    identifiers = {
        record.rule_id
        for record in result.policy_evaluations
    }

    assert not any(
        identifier.startswith("R-IN-")
        for identifier in identifiers
    )

    restricted_rule = next(
        record
        for record in result.policy_evaluations
        if record.rule_id == "R-OUT-003-REQUIRE"
    )

    assert restricted_rule.applicability == F

    assert restricted_rule.condition_result is None


def test_decision_precedence_independent_of_rule_order(p1):

    overrides = {
        "R-IN-006-PROHIBIT": T,
        "R-IN-003-VERIFY": F,
        "R-IN-008-REQUIRE": F,
    }

    original = run_evaluation(
        p1,
        direction=Direction.INBOUND,
        restricted=True,
        overrides=overrides,
    )

    reversed_policy = p1.model_copy(
        update={
            "rules": tuple(reversed(p1.rules)),
        }
    )

    reversed_result = run_evaluation(
        reversed_policy,
        direction=Direction.INBOUND,
        restricted=True,
        overrides=overrides,
    )

    assert original.outcome == reversed_result.outcome

    assert original.reason_codes == (
        reversed_result.reason_codes
    )


def test_unexpected_predicate_exception_fails_evaluation(b1):

    def fail(rule):

        raise RuntimeError(
            "simulated condition failure"
        )

    with pytest.raises(
        PolicyEvaluationError,
        match="simulated condition failure",
    ):

        run_evaluation(
            b1,
            condition_override=fail,
        )


def test_predicate_cannot_return_ordinary_boolean(b1):

    with pytest.raises(
        PolicyEvaluationError,
        match="Predicate must return PredicateResult",
    ):

        run_evaluation(
            b1,
            condition_override=lambda rule: True,
        )


def test_duplicate_registry_bindings_deduplicated():

    reference = RegistryBinding(
        registry=RegistryKind.SOURCE,
        record_id="TEST-SOURCE",
        record_version=1,
        record_sha256="a" * 64,
    )

    assert merge_registry_bindings(
        (reference,),
        (reference,),
    ) == (reference,)


def test_conflicting_registry_bindings_rejected():

    first = RegistryBinding(
        registry=RegistryKind.SOURCE,
        record_id="TEST-SOURCE",
        record_version=1,
        record_sha256="a" * 64,
    )

    second = first.model_copy(
        update={
            "record_version": 2,
            "record_sha256": "b" * 64,
        }
    )

    with pytest.raises(
        PolicyEvaluationError,
        match="Conflicting registry bindings",
    ):

        merge_registry_bindings(
            (first,),
            (second,),
        )


def test_domain_scoped_rule_not_applied(b1):

    changed = tuple(
        rule.model_copy(
            update={"domain_id": "UC02"}
        )
        if rule.rule_id == "R-OUT-001-PERMIT"
        else rule
        for rule in b1.rules
    )

    scoped_policy = b1.model_copy(
        update={
            "rules": changed,
        }
    )

    result = run_evaluation(scoped_policy)

    assert result.outcome == OutboundDecision.REJECT

    assert result.reason_codes == (
        "NO_EXPLICIT_PERMISSION",
    )


def test_missing_relevant_rules_fails_evaluation(b1):

    inbound_only = b1.model_copy(
        update={
            "rules": (
                find_rule(
                    b1,
                    "R-IN-001-PERMIT",
                ),
            ),
        }
    )

    with pytest.raises(
        PolicyEvaluationError,
        match="No policy evaluation records",
    ):

        run_evaluation(inbound_only)
