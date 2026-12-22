"""Deterministic construction of evaluated governance decisions."""

from __future__ import annotations

import hashlib
import json

from sa_dtag.governance.bindings import (
    build_request_binding_fields,
)

from sa_dtag.governance.context import GovernanceEvaluationContext

from sa_dtag.governance.decision_validity import (
    calculate_decision_valid_until,
)

from sa_dtag.governance.predicate_registry import (
    evaluate_governance_context,
)

from sa_dtag.schemas.common import Direction

from sa_dtag.schemas.governance import (
    DecisionBinding,
    InboundDecisionRecord,
    OutboundDecisionRecord,
)

from sa_dtag.schemas.requests import contract_digest


DecisionRecord = (
    OutboundDecisionRecord | InboundDecisionRecord
)


class DecisionConstructionError(RuntimeError):
    """A complete governance decision could not be constructed."""


def deterministic_decision_id(
    decision: DecisionRecord,
) -> str:
    """
    Generate an identity from complete decision content.

    The identity field itself is excluded to avoid
    circular hashing.
    """

    if not isinstance(
        decision,
        (
            OutboundDecisionRecord,
            InboundDecisionRecord,
        ),
    ):

        raise DecisionConstructionError(
            "Unsupported governance decision contract."
        )

    content = decision.model_dump(
        mode="json",
        exclude={"decision_id"},
    )

    canonical = json.dumps(
        content,

        sort_keys=True,

        separators=(",", ":"),

        ensure_ascii=False,

        allow_nan=False,
    )

    digest = hashlib.sha256(
        canonical.encode("utf-8")
    ).hexdigest()

    return f"DEC-{digest}"


def validate_decision_identity(
    decision: DecisionRecord,
) -> None:
    """Verify that the decision identifier matches its content."""

    expected = deterministic_decision_id(
        decision
    )

    if decision.decision_id != expected:

        raise DecisionConstructionError(
            "Governance decision identity does not match "
            "its canonical content."
        )


def construct_governance_decision(
    context: GovernanceEvaluationContext,
) -> DecisionRecord:
    """
    Evaluate one fresh governance context and construct
    an exact decision record.

    No externally supplied policy outcome is accepted.

    This function does not register decisions, deliver
    activities or modify protected digital twin state.
    """

    resolution = evaluate_governance_context(
        context
    )

    valid_until = calculate_decision_valid_until(
        context,
        resolution,
    )

    binding = DecisionBinding(
        **build_request_binding_fields(
            context.request,
            context.event,
        ),

        variant=context.variant,

        policy_set_id=context.policy_set.policy_set_id,

        policy_set_version=context.policy_set.policy_set_version,

        policy_set_sha256=contract_digest(
            context.policy_set
        ),

        registry_bindings=resolution.registry_bindings,
    )

    if context.direction == Direction.OUTBOUND:

        record_type = OutboundDecisionRecord

    elif context.direction == Direction.INBOUND:

        record_type = InboundDecisionRecord

    else:

        raise DecisionConstructionError(
            "Unsupported governance decision direction."
        )

    # Internal validated draft only. This identity is never
    # persisted or returned from the factory.

    draft = record_type(
        decision_id="DECISION-DRAFT",

        direction=context.direction,

        outcome=resolution.outcome,

        binding=binding,

        evaluated_at=context.evaluated_at,

        valid_until=valid_until,

        reason_codes=resolution.reason_codes,

        policy_evaluations=resolution.policy_evaluations,
    )

    content = draft.model_dump(
        mode="json"
    )

    content["decision_id"] = deterministic_decision_id(
        draft
    )

    decision = record_type.model_validate(
        content
    )

    validate_decision_identity(
        decision
    )

    return decision
