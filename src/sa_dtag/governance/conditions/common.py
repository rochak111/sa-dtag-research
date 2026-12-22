"""Shared outbound and inbound governance conditions."""

from __future__ import annotations

from datetime import datetime

from sa_dtag.governance.context import (
    GovernanceEvaluationContext,
)

from sa_dtag.governance.bindings import (
    build_request_binding_fields,
)

from sa_dtag.governance.evaluator import PredicateResult

from sa_dtag.schemas.common import (
    Direction,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    PolicyDirection,
    PolicyRule,
    PolicySet,
)

from sa_dtag.schemas.requests import (
    RecommendationCandidate,
    contract_digest,
)


class CommonConditionError(RuntimeError):
    """Invalid common governance condition invocation."""


def _result(truth: TruthValue) -> PredicateResult:

    return PredicateResult(truth=truth)


def active_policy_set_available(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """
    POL-COM-001.

    Confirm availability of the loaded policy set and
    membership of the evaluated rule.

    The calling governance engine remains responsible
    for obtaining the active policy set from its
    controlled policy provider.
    """

    policies = context.policy_set

    if policies is None:

        return _result(TruthValue.UNKNOWN)

    if not isinstance(policies, PolicySet):

        return _result(TruthValue.FALSE)

    if not policies.rules:

        return _result(TruthValue.UNKNOWN)

    if not any(
        configured_rule == rule
        for configured_rule in policies.rules
    ):

        return _result(TruthValue.FALSE)

    return _result(TruthValue.TRUE)


def request_context_consistent(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """
    POL-COM-002.

    Evaluate patient, domain, source and feedback-event
    context consistency.

    State-version consistency remains a separate concern.
    """

    unresolved = False

    if (
        context.configuration.domain.domain_id
        != context.domain_id
    ):

        return _result(TruthValue.FALSE)

    state = context.state

    if state is None:

        unresolved = True

    else:

        if (
            state.profile.patient_id != context.patient_id
            or state.profile.domain_id != context.domain_id
        ):

            return _result(TruthValue.FALSE)

    if context.direction == Direction.OUTBOUND:

        if context.event is not None:

            return _result(TruthValue.FALSE)

    else:

        event = context.event

        if event is None:

            unresolved = True

        else:

            if (
                event.patient_id != context.patient_id

                or event.domain_id != context.domain_id

                or event.source_id != context.source_id

                or event.event_id != context.request.event_id
            ):

                return _result(TruthValue.FALSE)

    if unresolved:

        return _result(TruthValue.UNKNOWN)

    return _result(TruthValue.TRUE)


def decision_trace_context_available(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """
    POL-COM-003.

    Confirm that the context required to construct a
    traceable governance decision is available.

    This condition does not claim that a decision or
    execution record has already been persisted.
    """

    policies = context.policy_set

    if policies is None:

        return _result(TruthValue.UNKNOWN)

    if not isinstance(policies, PolicySet):

        return _result(TruthValue.FALSE)

    metadata = (
        policies.policy_set_id,
        policies.policy_set_version,
        rule.rule_id,
        rule.policy_id,
        rule.policy_version,
        rule.reason_code,
        context.request_id,
        context.patient_id,
        context.domain_id,
        context.source_id,
    )

    if any(
        value is None or value == ""
        for value in metadata
    ):

        return _result(TruthValue.UNKNOWN)

    evaluation_time = context.evaluated_at

    if evaluation_time is None:

        return _result(TruthValue.UNKNOWN)

    if not isinstance(evaluation_time, datetime):

        return _result(TruthValue.FALSE)

    if (
        evaluation_time.tzinfo is None
        or evaluation_time.utcoffset() is None
    ):

        return _result(TruthValue.FALSE)

    # Confirm that the policy set is digestible.

    contract_digest(policies)

    # Confirm that registry-resolution scope remains active.
    # This call does not retrieve additional registry records.
    # Unexpected registry failures must propagate.

    context.registries.bindings()

    return _result(TruthValue.TRUE)


def exact_request_binding_available(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """
    POL-COM-004.

    Confirm availability and consistency of the exact
    request and operation binding fields.

    Execution-time applicability is subsequently
    revalidated by the enforcement component.
    """

    if (
        context.direction == Direction.INBOUND
        and context.event is None
    ):

        return _result(TruthValue.UNKNOWN)

    fields = context.request_binding_fields()

    expected = build_request_binding_fields(
        context.request,
        context.event,
    )

    missing_fields = (
        set(expected.keys())
        - set(fields.keys())
    )

    if missing_fields:

        return _result(TruthValue.UNKNOWN)

    if fields != expected:

        return _result(TruthValue.FALSE)

    if (
        fields["request_sha256"]
        != contract_digest(context.request)
    ):

        return _result(TruthValue.FALSE)

    if (
        fields["request_id"] != context.request_id

        or fields["patient_id"] != context.patient_id

        or fields["domain_id"] != context.domain_id

        or fields["source_id"] != context.source_id

        or fields["direction"] != context.direction

        or fields["expected_state_version"]
        != context.expected_state_version
    ):

        return _result(TruthValue.FALSE)

    operations = fields.get("operations")

    if not operations:

        return _result(TruthValue.UNKNOWN)

    if isinstance(
        context.request,
        RecommendationCandidate,
    ):

        expected_operation_count = 1

    else:

        expected_operation_count = len(
            context.request.operations
        )

    if len(operations) != expected_operation_count:

        return _result(TruthValue.FALSE)

    return _result(TruthValue.TRUE)


COMMON_CONDITIONS = {
    "active_policy_set_available":
        active_policy_set_available,

    "request_context_consistent":
        request_context_consistent,

    "decision_trace_context_available":
        decision_trace_context_available,

    "exact_request_binding_available":
        exact_request_binding_available,
}


COMMON_CONDITION_KEYS = frozenset(
    COMMON_CONDITIONS
)


def evaluate_common_condition(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """Dispatch an executable common policy condition."""

    if rule.direction != PolicyDirection.COMMON:

        raise CommonConditionError(
            "The supplied rule is not a common policy rule."
        )

    condition = COMMON_CONDITIONS.get(
        rule.condition_key
    )

    if condition is None:

        raise CommonConditionError(
            f"Unregistered common condition: {rule.condition_key}"
        )

    return condition(
        context,
        rule,
    )
