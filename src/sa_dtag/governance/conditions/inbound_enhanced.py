"""P1-specific enhanced inbound governance conditions."""

from __future__ import annotations

from sa_dtag.digital_twin.state_application import enum_value

from sa_dtag.governance.conditions.inbound_shared import (
    feedback_definition,
)

from sa_dtag.governance.context import GovernanceEvaluationContext

from sa_dtag.governance.evaluator import PredicateResult

from sa_dtag.governance.registry_resolution import (
    RegistryResolution,
    ResolutionStatus,
)

from sa_dtag.schemas.authority import (
    EvidenceKind,
    EvidenceStatus,
    SourceCapability,
    SourceRole,
    SourceStatus,
    VerificationStatus,
    transition_value_digest,
)

from sa_dtag.schemas.common import (
    Direction,
    StateCategory,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    PolicyDirection,
    PolicyRule,
)

from sa_dtag.schemas.requests import (
    StateTransition,
    contract_digest,
    feedback_content_digest,
)


class EnhancedInboundConditionError(RuntimeError):
    """Invalid enhanced inbound governance condition invocation."""


EXPECTED_EVIDENCE_KINDS = {
    "OBSERVATION_REPORTED":
        EvidenceKind.OBSERVATION_REFERENCE,

    "PERMISSION_CHANGE_REQUEST":
        EvidenceKind.PERMISSION_REFERENCE,

    "RESTRICTION_CHANGE_REQUEST":
        EvidenceKind.RESTRICTION_REFERENCE,
}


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


def _enhanced_inputs(
    context: GovernanceEvaluationContext,
):

    if not isinstance(
        context.request,
        StateTransition,
    ):

        raise EnhancedInboundConditionError(
            "Enhanced inbound conditions require a state transition."
        )

    event = context.event

    definition = feedback_definition(context)

    if event is None or definition is None:

        return None

    if not definition.requires_basic_authorization:

        raise EnhancedInboundConditionError(
            "Enhanced conditions are restricted-feedback conditions."
        )

    requirements = definition.enhanced_requirements

    if not (
        requirements.evidence_required

        and requirements.verification_required

        and requirements.operation_scope_required
    ):

        raise EnhancedInboundConditionError(
            "Inconsistent enhanced restricted-feedback configuration."
        )

    operations = context.request.operations

    # Shared eligibility independently rejects invalid bundles.

    if (
        len(operations) != 1

        or operations[0].target.category
        != StateCategory.CLINICAL_RELEVANT
    ):

        return None

    return (
        event,
        operations[0],
        requirements,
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


def evidence_provenance_valid(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-IN-002: exact evidence provenance and content binding."""

    inputs = _enhanced_inputs(context)

    if inputs is None:

        return _result(TruthValue.UNKNOWN)

    event, operation, _ = inputs

    resolution = context.registries.evidence(
        operation.claims.evidence_id
    )

    if resolution.status != ResolutionStatus.FOUND:

        return _result(
            TruthValue.UNKNOWN,
            resolution,
        )

    evidence = resolution.record

    expected_kind = EXPECTED_EVIDENCE_KINDS.get(
        enum_value(event.kind)
    )

    if expected_kind is None:

        return _result(
            TruthValue.UNKNOWN,
            resolution,
        )

    if (
        evidence.status != EvidenceStatus.AVAILABLE

        or evidence.kind != expected_kind

        or evidence.source_id != event.source_id

        or evidence.event_id != event.event_id

        or evidence.patient_id != context.patient_id

        or evidence.domain_id != context.domain_id

        or evidence.subject_reference_id
        != operation.target.resource_id

        or evidence.event_content_sha256
        != feedback_content_digest(event)
    ):

        return _result(
            TruthValue.FALSE,
            resolution,
        )

    if evidence.value_sha256 is None:

        return _result(
            TruthValue.UNKNOWN,
            resolution,
        )

    if (
        evidence.value_sha256
        != transition_value_digest(operation.value)
    ):

        return _result(
            TruthValue.FALSE,
            resolution,
        )

    return _result(
        TruthValue.TRUE,
        resolution,
    )


def verification_invalid_or_conflicting(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-IN-003: explicit invalidity or conflicting evidence."""

    inputs = _enhanced_inputs(context)

    if inputs is None:

        return _result(TruthValue.UNKNOWN)

    _, operation, _ = inputs

    evidence_resolution = context.registries.evidence(
        operation.claims.evidence_id
    )

    verification_resolution = context.registries.verification(
        operation.claims.verification_id
    )

    evidence = evidence_resolution.record

    verification = verification_resolution.record

    # Explicit invalidity takes precedence over missing information.

    if (
        evidence is not None

        and evidence.status == EvidenceStatus.CONFLICTED
    ) or (
        verification is not None

        and verification.status == VerificationStatus.INVALID
    ):

        return _result(
            TruthValue.TRUE,
            evidence_resolution,
            verification_resolution,
        )

    if (
        evidence is None

        or verification is None
    ):

        return _result(
            TruthValue.UNKNOWN,
            evidence_resolution,
            verification_resolution,
        )

    return _result(
        TruthValue.FALSE,
        evidence_resolution,
        verification_resolution,
    )


def verification_context_valid(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-IN-003: contextual independent verification."""

    inputs = _enhanced_inputs(context)

    if inputs is None:

        return _result(TruthValue.UNKNOWN)

    event, operation, _ = inputs

    evidence_resolution = context.registries.evidence(
        operation.claims.evidence_id
    )

    verification_resolution = context.registries.verification(
        operation.claims.verification_id
    )

    evidence = evidence_resolution.record

    verification = verification_resolution.record

    if evidence is None or verification is None:

        return _result(
            TruthValue.UNKNOWN,
            evidence_resolution,
            verification_resolution,
        )

    if (
        evidence.status != EvidenceStatus.AVAILABLE

        or verification.status != VerificationStatus.VERIFIED

        or verification.evidence_id != evidence.evidence_id

        or verification.patient_id != context.patient_id

        or verification.domain_id != context.domain_id

        or verification.source_id != event.source_id

        or verification.event_id != event.event_id

        or verification.evidence_record_sha256
        != contract_digest(evidence)
    ):

        return _result(
            TruthValue.FALSE,
            evidence_resolution,
            verification_resolution,
        )

    verifier_resolution = context.registries.source(
        verification.verifier_source_id
    )

    if verifier_resolution.status != ResolutionStatus.FOUND:

        return _result(
            TruthValue.UNKNOWN,
            evidence_resolution,
            verification_resolution,
            verifier_resolution,
        )

    verifier = verifier_resolution.record

    if (
        verifier.status != SourceStatus.ACTIVE

        or verifier.role != SourceRole.VERIFICATION_SERVICE

        or SourceCapability.VERIFY_EVIDENCE
        not in verifier.capabilities

        or not _source_context_matches(
            verifier,
            context,
        )

        or verifier.source_id == event.source_id

        or verifier.registered_at > verification.assessed_at
    ):

        return _result(
            TruthValue.FALSE,
            evidence_resolution,
            verification_resolution,
            verifier_resolution,
        )

    return _result(
        TruthValue.TRUE,
        evidence_resolution,
        verification_resolution,
        verifier_resolution,
    )


def feedback_evidence_fresh(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-IN-004: enhanced temporal validity and freshness."""

    inputs = _enhanced_inputs(context)

    if inputs is None:

        return _result(TruthValue.UNKNOWN)

    event, operation, requirements = inputs

    maximum_age = requirements.max_age_seconds

    if type(maximum_age) is not int or maximum_age <= 0:

        raise EnhancedInboundConditionError(
            "Invalid enhanced feedback freshness threshold."
        )

    age = (
        context.evaluated_at
        - event.occurred_at
    ).total_seconds()

    if not 0 <= age < maximum_age:

        return _result(TruthValue.FALSE)

    evidence_resolution = context.registries.evidence(
        operation.claims.evidence_id
    )

    verification_resolution = context.registries.verification(
        operation.claims.verification_id
    )

    evidence = evidence_resolution.record

    verification = verification_resolution.record

    if evidence is None or verification is None:

        return _result(
            TruthValue.UNKNOWN,
            evidence_resolution,
            verification_resolution,
        )

    if not (
        evidence.observed_at == event.occurred_at

        and evidence.observed_at

        <= evidence.recorded_at

        <= verification.assessed_at

        <= context.evaluated_at
    ):

        return _result(
            TruthValue.FALSE,
            evidence_resolution,
            verification_resolution,
        )

    return _result(
        TruthValue.TRUE,
        evidence_resolution,
        verification_resolution,
    )


def exact_authorization_scope_valid(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-IN-005: exact operation-specific authorization scope."""

    inputs = _enhanced_inputs(context)

    if inputs is None:

        return _result(TruthValue.UNKNOWN)

    _, operation, _ = inputs

    resolution = context.registries.authorization(
        operation.claims.authorization_id
    )

    if resolution.status != ResolutionStatus.FOUND:

        return _result(
            TruthValue.UNKNOWN,
            resolution,
        )

    authorization = resolution.record

    scope = authorization.scope

    if (
        scope.direction != Direction.INBOUND

        or scope.patient_id != context.patient_id

        or scope.domain_id != context.domain_id

        or authorization.subject_source_id != context.source_id

        or enum_value(scope.action)
        != enum_value(operation.action)
    ):

        return _result(
            TruthValue.FALSE,
            resolution,
        )

    comparisons = (
        (
            scope.target,
            operation.target,
        ),
        (
            scope.value_sha256,
            transition_value_digest(operation.value),
        ),
        (
            scope.evidence_id,
            operation.claims.evidence_id,
        ),
    )

    unresolved = False

    for actual, expected in comparisons:

        if actual is None or expected is None:

            unresolved = True

            continue

        if actual != expected:

            return _result(
                TruthValue.FALSE,
                resolution,
            )

    if unresolved:

        return _result(
            TruthValue.UNKNOWN,
            resolution,
        )

    return _result(
        TruthValue.TRUE,
        resolution,
    )


def enhanced_feedback_information_complete(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """POL-IN-009: complete, mutually consistent enhanced claims."""

    inputs = _enhanced_inputs(context)

    if inputs is None:

        return _result(TruthValue.UNKNOWN)

    event, operation, _ = inputs

    for field in (
        "authorization_id",
        "evidence_id",
        "verification_id",
    ):

        event_reference = getattr(
            event.claims,
            field,
        )

        operation_reference = getattr(
            operation.claims,
            field,
        )

        if (
            event_reference is None

            or operation_reference is None

            or event_reference != operation_reference
        ):

            return _result(TruthValue.FALSE)

    # Claim completeness is not equivalent to authenticity.
    # Actual record resolution occurs in the other conditions.

    return _result(TruthValue.TRUE)


ENHANCED_INBOUND_CONDITIONS = {
    "evidence_provenance_valid":
        evidence_provenance_valid,

    "verification_invalid_or_conflicting":
        verification_invalid_or_conflicting,

    "verification_context_valid":
        verification_context_valid,

    "feedback_evidence_fresh":
        feedback_evidence_fresh,

    "exact_authorization_scope_valid":
        exact_authorization_scope_valid,

    "enhanced_feedback_information_complete":
        enhanced_feedback_information_complete,
}


ENHANCED_INBOUND_CONDITION_KEYS = frozenset(
    ENHANCED_INBOUND_CONDITIONS
)


def evaluate_enhanced_inbound_condition(
    context: GovernanceEvaluationContext,
    rule: PolicyRule,
) -> PredicateResult:
    """Dispatch an enhanced P1 inbound condition."""

    if context.variant != ExperimentalVariant.P1:

        raise EnhancedInboundConditionError(
            "Enhanced inbound conditions are P1-only."
        )

    if rule.direction != PolicyDirection.INBOUND:

        raise EnhancedInboundConditionError(
            "The supplied rule is not an inbound rule."
        )

    condition = ENHANCED_INBOUND_CONDITIONS.get(
        rule.condition_key
    )

    if condition is None:

        raise EnhancedInboundConditionError(
            f"Unregistered enhanced inbound condition: "
            f"{rule.condition_key}"
        )

    return condition(
        context,
        rule,
    )
