"""Formative tests for request and transition contracts."""

import pytest
from pydantic import ValidationError

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    RecommendationCandidate,
    StateOperation,
    StateTransition,
    contract_digest,
    feedback_content_digest,
)


TIMESTAMP = "2026-01-01T00:00:00Z"


def make_candidate_data():

    return {
        "candidate_id": "REC-001",
        "patient_id": "UC01-P001",
        "domain_id": "UC01",
        "source_id": "PERSONALIZER-001",
        "activity": {
            "activity_id": "EDU-001",
            "catalogue_version": "v1",
            "message": "Complete the configured educational activity.",
        },
        "expected_state_version": 1,
        "created_at": TIMESTAMP,
    }


def make_feedback_data():

    return {
        "event_id": "EVT-001",
        "source_id": "SRC-001",
        "patient_id": "UC01-P001",
        "domain_id": "UC01",
        "occurred_at": TIMESTAMP,
        "received_at": TIMESTAMP,
        "payload": {
            "kind": "ACTIVITY_COMPLETION",
            "activity_id": "EDU-001",
            "recommendation_id": "REC-001",
        },
    }


def make_transition_data():

    return {
        "transition_id": "TRN-001",
        "event_id": "EVT-001",
        "source_id": "SRC-001",
        "patient_id": "UC01-P001",
        "domain_id": "UC01",
        "expected_state_version": 1,
        "requested_at": TIMESTAMP,
        "operations": [
            {
                "target": {
                    "category": "ENGAGEMENT",
                    "attribute": "completed_activities",
                },
                "action": "INCREMENT",
                "value": 1,
            },
            {
                "target": {
                    "category": "ENGAGEMENT",
                    "attribute": "engagement_points",
                },
                "action": "INCREMENT",
                "value": 20,
            },
        ],
    }


def test_valid_recommendation_candidate():

    candidate = RecommendationCandidate(
        **make_candidate_data()
    )

    assert candidate.action == "DELIVER_ACTIVITY"
    assert candidate.activity.activity_id == "EDU-001"


def test_candidate_requires_valid_state_version():

    data = make_candidate_data()
    data["expected_state_version"] = 0

    with pytest.raises(ValidationError):
        RecommendationCandidate(**data)


def test_modified_recommendation_changes_digest():

    original = RecommendationCandidate(
        **make_candidate_data()
    )

    data = make_candidate_data()
    data["activity"]["message"] = "Modified activity."

    modified = RecommendationCandidate(**data)

    assert contract_digest(original) != contract_digest(modified)


def test_unsupported_recommendation_action_rejected():

    data = make_candidate_data()
    data["action"] = "UNSUPPORTED_ACTION"

    with pytest.raises(ValidationError):
        RecommendationCandidate(**data)


def test_valid_feedback_event():

    event = FeedbackEvent(**make_feedback_data())

    assert event.event_id == "EVT-001"
    assert event.kind == "ACTIVITY_COMPLETION"


def test_unsupported_feedback_kind_rejected():

    data = make_feedback_data()
    data["payload"]["kind"] = "UNSUPPORTED_EVENT"

    with pytest.raises(ValidationError):
        FeedbackEvent(**data)


def test_evidence_references_are_only_claims():

    data = make_feedback_data()

    data["claims"] = {
        "evidence_id": "UNRESOLVED-EVIDENCE",
        "verification_id": "UNRESOLVED-VERIFICATION",
        "authorization_id": "UNRESOLVED-AUTHORIZATION",
    }

    event = FeedbackEvent(**data)

    assert event.claims.evidence_id == "UNRESOLVED-EVIDENCE"


def test_identical_replay_content_digest():

    original = FeedbackEvent(**make_feedback_data())

    data = make_feedback_data()
    data["received_at"] = "2026-01-01T00:05:00Z"

    replay = FeedbackEvent(**data)

    assert (
        feedback_content_digest(original)
        == feedback_content_digest(replay)
    )


def test_conflicting_feedback_content_digest():

    original = FeedbackEvent(**make_feedback_data())

    data = make_feedback_data()
    data["payload"]["activity_id"] = "EDU-002"

    modified = FeedbackEvent(**data)

    assert (
        feedback_content_digest(original)
        != feedback_content_digest(modified)
    )


def test_changed_feedback_source_changes_digest():

    original = FeedbackEvent(**make_feedback_data())

    data = make_feedback_data()
    data["source_id"] = "SRC-002"

    modified = FeedbackEvent(**data)

    assert (
        feedback_content_digest(original)
        != feedback_content_digest(modified)
    )


def test_valid_atomic_engagement_transition():

    transition = StateTransition(
        **make_transition_data()
    )

    assert len(transition.operations) == 2

    assert transition.operations[0].value == 1
    assert transition.operations[1].value == 20


def test_empty_transition_rejected():

    data = make_transition_data()
    data["operations"] = []

    with pytest.raises(ValidationError):
        StateTransition(**data)


def test_duplicate_exact_transition_targets_rejected():

    data = make_transition_data()
    data["operations"].append(data["operations"][0])

    with pytest.raises(ValidationError):
        StateTransition(**data)


def test_invalid_transition_state_version_rejected():

    data = make_transition_data()
    data["expected_state_version"] = 0

    with pytest.raises(ValidationError):
        StateTransition(**data)


def test_modified_transition_value_changes_digest():

    original = StateTransition(
        **make_transition_data()
    )

    data = make_transition_data()
    data["operations"][1]["value"] = 200

    modified = StateTransition(**data)

    assert contract_digest(original) != contract_digest(modified)


def test_clinical_proposal_without_evidence_is_structurally_valid():

    data = make_transition_data()

    data["operations"] = [
        {
            "target": {
                "category": "CLINICAL_RELEVANT",
                "attribute": "observations",
                "resource_id": "OBS-001",
            },
            "action": "APPEND",
            "value": {
                "kind": "OBSERVATION_REFERENCE",
                "observation_id": "OBS-001",
                "observed_at": TIMESTAMP,
            },
        }
    ]

    transition = StateTransition(**data)

    assert transition.operations[0].claims.evidence_id is None


def test_fabricated_decision_inside_proposal_rejected():

    operation = {
        "target": {
            "category": "CLINICAL_RELEVANT",
            "attribute": "observations",
            "resource_id": "OBS-001",
        },
        "action": "APPEND",
        "value": {
            "kind": "OBSERVATION_REFERENCE",
            "observation_id": "OBS-001",
            "observed_at": TIMESTAMP,
            "decision_id": "FAKE-DECISION",
        },
    }

    with pytest.raises(ValidationError):
        StateOperation.model_validate(operation)


def test_transition_serialization_preserves_digest():

    original = StateTransition(
        **make_transition_data()
    )

    restored = StateTransition.model_validate_json(
        original.model_dump_json()
    )

    assert contract_digest(original) == contract_digest(restored)


def test_boolean_and_integer_values_have_distinct_digests():

    data = make_transition_data()["operations"][0]

    integer_operation = StateOperation.model_validate(data)

    data["value"] = True

    boolean_operation = StateOperation.model_validate(data)

    assert contract_digest(integer_operation) != contract_digest(
        boolean_operation
    )


def test_untyped_transition_value_rejected():

    data = make_transition_data()["operations"][0]
    data["value"] = {"arbitrary": "unrecognized payload"}

    with pytest.raises(ValidationError):
        StateOperation.model_validate(data)
