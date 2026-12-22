from datetime import timedelta
from pathlib import Path

import pytest

from sa_dtag.digital_twin.state_application import (
    StateApplicationError,
    build_next_state,
)

from sa_dtag.governance.bindings import (
    build_request_binding_fields,
)

from sa_dtag.schemas.common import (
    Direction,
    InboundDecision,
    PolicyEffect,
    StateCategory,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    DecisionBinding,
    ExperimentalVariant,
    InboundDecisionRecord,
    LogicalPolicyID,
    NonAuthorizingOutcome,
    PolicyEvaluationRecord,
    RegistryBinding,
    RegistryKind,
)

from sa_dtag.schemas.requests import (
    ActivityFeedbackPayload,
    EvidenceClaims,
    FeedbackEvent,
    ParticipationValue,
    PermissionFeedbackPayload,
    PermissionValue,
    RestrictionFeedbackPayload,
    RestrictionValue,
    StateAction,
    StateOperation,
    StateTarget,
    StateTransition,
    contract_digest,
)

from sa_dtag.schemas.state import (
    AdmissionOrigin,
    ParticipationKind,
    PermissionStatus,
)

from sa_dtag.simulation.configuration import (
    load_domain_configuration,
)

from sa_dtag.simulation.fixtures import (
    SIMULATION_TIME,
    generate_fixture_bundle,
)


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def bundle():

    return generate_fixture_bundle(ROOT)


def configuration(domain_id):

    return load_domain_configuration(
        ROOT / f"configs/domains/{domain_id.lower()}.yaml",
        ROOT / "configs/domains/shared_feedback_v1.yaml",
    )


def inputs(bundle, domain_id, kind):

    event = next(
        item
        for item in bundle["feedback_events.json"]
        if item.domain_id == domain_id
        and str(item.kind) == kind
    )

    transition = next(
        item
        for item in bundle["state_transitions.json"]
        if item.event_id == event.event_id
    )

    state = next(
        item
        for item in bundle["initial_states.json"]
        if item.patient_id == event.patient_id
        and item.domain_id == domain_id
    )

    return state, event, transition


def authorization_binding(authorization_id):

    return RegistryBinding(
        registry=RegistryKind.AUTHORIZATION,
        record_id=authorization_id,
        record_version=1,
        record_sha256="a" * 64,
    )


def make_decision(
    event,
    transition,
    registry_bindings=(),
    authorized=True,
):

    binding = DecisionBinding(
        **build_request_binding_fields(
            transition,
            event,
        ),
        variant=ExperimentalVariant.P1,
        policy_set_id="TEST-POLICY-SET",
        policy_set_version="v1",
        policy_set_sha256="a" * 64,
        registry_bindings=registry_bindings,
    )

    evaluation = PolicyEvaluationRecord(
        rule_id="TEST-RULE",
        policy_id=next(iter(LogicalPolicyID)),
        policy_version="v1",
        effect=(
            PolicyEffect.PERMIT
            if authorized
            else PolicyEffect.REQUIRE
        ),
        applicability=TruthValue.TRUE,
        condition_result=(
            TruthValue.TRUE
            if authorized
            else TruthValue.FALSE
        ),
        blocking_outcome=(
            None
            if authorized
            else NonAuthorizingOutcome.REJECT
        ),
        reason_code="TEST_RESULT",
    )

    return InboundDecisionRecord(
        decision_id=(
            f"TEST-DECISION-{transition.transition_id}"
        ),
        direction=Direction.INBOUND,
        outcome=(
            InboundDecision.AUTHORIZE_UPDATE
            if authorized
            else InboundDecision.REJECT
        ),
        binding=binding,
        evaluated_at=SIMULATION_TIME,
        valid_until=(
            SIMULATION_TIME + timedelta(minutes=15)
            if authorized
            else None
        ),
        reason_codes=("TEST_RESULT",),
        policy_evaluations=(evaluation,),
    )


def apply(
    state,
    event,
    transition,
    decision=None,
    applied_at=SIMULATION_TIME,
):

    if decision is None:

        decision = make_decision(
            event,
            transition,
        )

    return build_next_state(
        state,
        event,
        transition,
        decision,
        configuration(state.domain_id),
        applied_at,
    )


def replace_operation(
    transition,
    index,
    **updates,
):

    operations = list(transition.operations)

    operations[index] = (
        operations[index].model_copy(
            update=updates
        )
    )

    return transition.model_copy(
        update={
            "operations": tuple(operations),
        }
    )


@pytest.mark.parametrize(
    "domain_id",
    ["UC01", "UC02"],
)
def test_completion_state_application(
    bundle,
    domain_id,
):

    state, event, transition = inputs(
        bundle,
        domain_id,
        "ACTIVITY_COMPLETION",
    )

    original_digest = contract_digest(state)

    result = apply(
        state,
        event,
        transition,
    )

    assert result.state_version == 2

    assert result.engagement.completed_activities == 1

    assert result.engagement.engagement_points == 20

    assert len(
        result.engagement.participation_history
    ) == 1

    assert result.profile == state.profile

    assert result.clinical_relevant == state.clinical_relevant

    assert contract_digest(state) == original_digest


@pytest.mark.parametrize(
    "domain_id",
    ["UC01", "UC02"],
)
def test_governed_observation_state_application(
    bundle,
    domain_id,
):

    state, event, transition = inputs(
        bundle,
        domain_id,
        "OBSERVATION_REPORTED",
    )

    authorization_id = (
        transition.operations[0]
        .claims.authorization_id
    )

    decision = make_decision(
        event,
        transition,
        registry_bindings=(
            authorization_binding(authorization_id),
        ),
    )

    result = apply(
        state,
        event,
        transition,
        decision,
    )

    reference = result.clinical_relevant.observations[0]

    assert reference.origin == (
        AdmissionOrigin.GOVERNED_TRANSITION
    )

    assert reference.decision_id == decision.decision_id

    assert reference.authorization_id == authorization_id

    assert reference.event_id == event.event_id

    assert reference.evidence_id == (
        transition.operations[0].claims.evidence_id
    )

    assert result.engagement == state.engagement

    assert result.profile == state.profile

    assert not state.clinical_relevant.observations


def test_self_reported_completion(bundle):

    state, original, transition = inputs(
        bundle,
        "UC01",
        "ACTIVITY_COMPLETION",
    )

    event = original.model_copy(
        update={
            "payload": ActivityFeedbackPayload(
                kind="SELF_REPORTED_COMPLETION",
                activity_id="UC01-REF-001",
            ),
        }
    )

    modified = replace_operation(
        transition,
        1,
        value=5,
    )

    modified = replace_operation(
        modified,
        2,
        value=ParticipationValue(
            kind="PARTICIPATION_REFERENCE",
            activity_id="UC01-REF-001",
            participation_kind=(
                ParticipationKind.SELF_REPORTED_COMPLETION
            ),
            recorded_at=event.occurred_at,
        ),
    )

    result = apply(
        state,
        event,
        modified,
    )

    assert result.engagement.engagement_points == 5

    assert (
        result.engagement.participation_history[0]
        .participation_kind
        == ParticipationKind.SELF_REPORTED_COMPLETION
    )


def test_incorrect_reward_rejected(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "ACTIVITY_COMPLETION",
    )

    modified = replace_operation(
        transition,
        1,
        value=999,
    )

    with pytest.raises(
        StateApplicationError,
        match="reward",
    ):

        apply(state, event, modified)


def test_incorrect_completion_increment(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "ACTIVITY_COMPLETION",
    )

    modified = replace_operation(
        transition,
        0,
        value=2,
    )

    with pytest.raises(
        StateApplicationError,
        match="completion increment",
    ):

        apply(state, event, modified)


def test_incomplete_engagement_bundle(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "ACTIVITY_COMPLETION",
    )

    modified = transition.model_copy(
        update={
            "operations": transition.operations[:2],
        }
    )

    with pytest.raises(
        StateApplicationError,
        match="engagement operation bundle",
    ):

        apply(state, event, modified)


def test_participation_reference_mismatch(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "ACTIVITY_COMPLETION",
    )

    target = transition.operations[2].target.model_copy(
        update={
            "resource_id": "WRONG-EVENT",
        }
    )

    modified = replace_operation(
        transition,
        2,
        target=target,
    )

    with pytest.raises(
        StateApplicationError,
        match="Participation reference",
    ):

        apply(state, event, modified)


def test_duplicate_participation_rejected(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "ACTIVITY_COMPLETION",
    )

    proposed = apply(
        state,
        event,
        transition,
    )

    duplicate_state = state.model_copy(
        update={
            "engagement": proposed.engagement,
        }
    )

    with pytest.raises(
        StateApplicationError,
        match="already exists",
    ):

        apply(
            duplicate_state,
            event,
            transition,
        )


def test_non_authorizing_decision_rejected(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "ACTIVITY_COMPLETION",
    )

    decision = make_decision(
        event,
        transition,
        authorized=False,
    )

    with pytest.raises(
        StateApplicationError,
        match="authorizing decision",
    ):

        apply(state, event, transition, decision)


def test_decision_binding_mismatch(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "ACTIVITY_COMPLETION",
    )

    decision = make_decision(event, transition)

    decision = decision.model_copy(
        update={
            "binding": decision.binding.model_copy(
                update={
                    "request_sha256": "0" * 64,
                }
            ),
        }
    )

    with pytest.raises(
        StateApplicationError,
        match="binding mismatch",
    ):

        apply(state, event, transition, decision)


def test_state_version_mismatch(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "ACTIVITY_COMPLETION",
    )

    modified = transition.model_copy(
        update={
            "expected_state_version": 2,
        }
    )

    with pytest.raises(
        StateApplicationError,
        match="state version",
    ):

        apply(state, event, modified)


def test_expired_decision_rejected(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "ACTIVITY_COMPLETION",
    )

    with pytest.raises(
        StateApplicationError,
        match="validity period",
    ):

        apply(
            state,
            event,
            transition,
            applied_at=(
                SIMULATION_TIME
                + timedelta(minutes=15)
            ),
        )


def test_event_context_mismatch(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "ACTIVITY_COMPLETION",
    )

    modified_event = event.model_copy(
        update={
            "patient_id": "DIFFERENT-PATIENT",
        }
    )

    with pytest.raises(
        StateApplicationError,
        match="context mismatch",
    ):

        apply(
            state,
            modified_event,
            transition,
        )


def test_missing_authorization_binding(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "OBSERVATION_REPORTED",
    )

    with pytest.raises(
        StateApplicationError,
        match="not bound to decision",
    ):

        apply(state, event, transition)


def test_missing_observation_evidence_identifier(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "OBSERVATION_REPORTED",
    )

    operation = transition.operations[0]

    claims = operation.claims.model_copy(
        update={
            "evidence_id": None,
        }
    )

    modified = replace_operation(
        transition,
        0,
        claims=claims,
    )

    decision = make_decision(
        event,
        modified,
        registry_bindings=(
            authorization_binding(
                claims.authorization_id
            ),
        ),
    )

    with pytest.raises(
        StateApplicationError,
        match="evidence and verification identifiers",
    ):

        apply(
            state,
            event,
            modified,
            decision,
        )


def test_observation_target_mismatch(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "OBSERVATION_REPORTED",
    )

    operation = transition.operations[0]

    target = operation.target.model_copy(
        update={
            "resource_id": "WRONG-OBSERVATION",
        }
    )

    modified = replace_operation(
        transition,
        0,
        target=target,
    )

    decision = make_decision(
        event,
        modified,
        registry_bindings=(
            authorization_binding(
                operation.claims.authorization_id
            ),
        ),
    )

    with pytest.raises(
        StateApplicationError,
        match="Observation reference",
    ):

        apply(
            state,
            event,
            modified,
            decision,
        )


def restricted_test_inputs(
    state,
    payload,
    target,
    value,
):

    claims = EvidenceClaims(
        authorization_id="TEST-INBOUND-AUTH",
        evidence_id="TEST-EVIDENCE",
        verification_id="TEST-VERIFICATION",
    )

    event = FeedbackEvent(
        event_id="TEST-RESTRICTED-EVENT",
        source_id="UC01-AUTHORITY",
        patient_id=state.patient_id,
        domain_id=state.domain_id,
        occurred_at=(
            SIMULATION_TIME - timedelta(minutes=1)
        ),
        received_at=SIMULATION_TIME,
        payload=payload,
        claims=claims,
    )

    transition = StateTransition(
        transition_id="TEST-RESTRICTED-TRANSITION",
        event_id=event.event_id,
        source_id=event.source_id,
        patient_id=state.patient_id,
        domain_id=state.domain_id,
        expected_state_version=state.state_version,
        requested_at=SIMULATION_TIME,
        operations=(
            StateOperation(
                target=target,
                action=StateAction.UPSERT,
                value=value,
                claims=claims,
            ),
        ),
    )

    decision = make_decision(
        event,
        transition,
        registry_bindings=(
            authorization_binding(
                claims.authorization_id
            ),
        ),
    )

    return event, transition, decision


def test_permission_reference_upsert(bundle):

    state = bundle["initial_states.json"][0]

    existing = state.clinical_relevant.permissions[0]

    event, transition, decision = restricted_test_inputs(
        state,
        PermissionFeedbackPayload(
            kind="PERMISSION_CHANGE_REQUEST",
            permission_id=existing.permission_id,
            activity_id=existing.activity_id,
            requested_status=PermissionStatus.REVOKED,
        ),
        StateTarget(
            category=StateCategory.CLINICAL_RELEVANT,
            attribute="permissions",
            resource_id=existing.permission_id,
        ),
        PermissionValue(
            kind="PERMISSION_REFERENCE",
            permission_id=existing.permission_id,
            activity_id=existing.activity_id,
            status=PermissionStatus.REVOKED,
        ),
    )

    result = apply(
        state,
        event,
        transition,
        decision,
    )

    assert len(result.clinical_relevant.permissions) == 1

    reference = result.clinical_relevant.permissions[0]

    assert reference.status == PermissionStatus.REVOKED

    assert reference.decision_id == decision.decision_id

    assert existing.status == PermissionStatus.ACTIVE

    assert result.engagement == state.engagement


def test_restriction_reference_upsert(bundle):

    state = bundle["initial_states.json"][0]

    event, transition, decision = restricted_test_inputs(
        state,
        RestrictionFeedbackPayload(
            kind="RESTRICTION_CHANGE_REQUEST",
            restriction_id="TEST-RESTRICTION",
        ),
        StateTarget(
            category=StateCategory.CLINICAL_RELEVANT,
            attribute="restrictions",
            resource_id="TEST-RESTRICTION",
        ),
        RestrictionValue(
            kind="RESTRICTION_REFERENCE",
            restriction_id="TEST-RESTRICTION",
        ),
    )

    result = apply(
        state,
        event,
        transition,
        decision,
    )

    reference = result.clinical_relevant.restrictions[0]

    assert reference.restriction_id == "TEST-RESTRICTION"

    assert reference.decision_id == decision.decision_id

    assert result.profile == state.profile

    assert result.engagement == state.engagement


def test_unsupported_profile_operation_rejected(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "ACTIVITY_COMPLETION",
    )

    modified = transition.model_copy(
        update={
            "operations": (
                StateOperation(
                    target=StateTarget(
                        category=StateCategory.PROFILE,
                        attribute="participation_enabled",
                    ),
                    action=StateAction.SET,
                    value=False,
                ),
            ),
        }
    )

    with pytest.raises(
        StateApplicationError,
        match="outside domain template",
    ):

        apply(
            state,
            event,
            modified,
        )


def test_application_timestamp_mismatch(bundle):

    state, event, transition = inputs(
        bundle,
        "UC01",
        "ACTIVITY_COMPLETION",
    )

    decision = make_decision(event, transition)

    decision = decision.model_copy(
        update={
            "evaluated_at": (
                SIMULATION_TIME
                - timedelta(minutes=1)
            ),
        }
    )

    with pytest.raises(
        StateApplicationError,
        match="timestamp mismatch",
    ):

        apply(
            state,
            event,
            transition,
            decision,
            applied_at=(
                SIMULATION_TIME
                - timedelta(seconds=1)
            ),
        )
