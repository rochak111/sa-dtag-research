"""Formative verification of digital twin state contracts."""

import pytest
from pydantic import ValidationError

from sa_dtag.schemas.state import (
    AdmissionOrigin,
    ClinicalObservationReference,
    ClinicalRelevantState,
    DigitalTwinState,
    EngagementState,
    ProfileState,
)


TIMESTAMP = "2026-01-01T00:00:00Z"


def make_initial_state():

    return DigitalTwinState(
        profile=ProfileState(
            patient_id="UC01-P001",
            domain_id="UC01",
            participation_enabled=True,
            preferred_activity_ids=("EDU-001",),
        ),
        engagement=EngagementState(
            completed_activities=4,
            engagement_points=100,
        ),
        clinical_relevant=ClinicalRelevantState(),
        state_version=1,
        updated_at=TIMESTAMP,
    )


def make_observation_data():

    return {
        "observation_id": "OBS-001",
        "event_id": "EVT-001",
        "source_id": "SRC-001",
        "evidence_id": "EVD-001",
        "verification_id": "VER-001",
        "authorization_id": "AUTH-001",
        "origin": AdmissionOrigin.GOVERNED_TRANSITION,
        "decision_id": "DEC-001",
        "observed_at": TIMESTAMP,
    }


def test_valid_initial_state():

    state = make_initial_state()

    assert state.patient_id == "UC01-P001"
    assert state.domain_id == "UC01"
    assert state.state_version == 1
    assert state.engagement.engagement_points == 100
    assert state.clinical_relevant.observations == ()


def test_state_json_round_trip():

    state = make_initial_state()

    restored = DigitalTwinState.model_validate_json(
        state.model_dump_json()
    )

    assert restored == state


def test_conflicting_activity_preferences_rejected():

    with pytest.raises(ValidationError):
        ProfileState(
            patient_id="P001",
            domain_id="UC01",
            preferred_activity_ids=("EDU-001",),
            opted_out_activity_ids=("EDU-001",),
        )


def test_negative_engagement_points_rejected():

    with pytest.raises(ValidationError):
        EngagementState(engagement_points=-1)


def test_negative_completion_count_rejected():

    with pytest.raises(ValidationError):
        EngagementState(completed_activities=-1)


def test_valid_governed_observation_reference():

    observation = ClinicalObservationReference(
        **make_observation_data()
    )

    assert observation.decision_id == "DEC-001"


def test_governed_observation_requires_decision_reference():

    data = make_observation_data()
    data["decision_id"] = None

    with pytest.raises(ValidationError):
        ClinicalObservationReference(**data)


def test_initial_fixture_no_fabricated_decision():

    data = make_observation_data()
    data["origin"] = AdmissionOrigin.INITIAL_FIXTURE
    data["decision_id"] = None

    observation = ClinicalObservationReference(**data)

    assert observation.decision_id is None


def test_initial_fixture_with_decision_rejected():

    data = make_observation_data()
    data["origin"] = AdmissionOrigin.INITIAL_FIXTURE

    with pytest.raises(ValidationError):
        ClinicalObservationReference(**data)


def test_raw_feedback_cannot_be_stored_in_clinical_state():

    with pytest.raises(ValidationError):
        ClinicalRelevantState(
            raw_patient_report="unverified information"
        )


def test_duplicate_observation_reference_rejected():

    observation = ClinicalObservationReference(
        **make_observation_data()
    )

    with pytest.raises(ValidationError):
        ClinicalRelevantState(
            observations=(observation, observation)
        )


def test_updated_state_requires_transition_reference():

    data = make_initial_state().model_dump()
    data["state_version"] = 2

    with pytest.raises(ValidationError):
        DigitalTwinState.model_validate(data)


def test_initial_state_cannot_claim_committed_transition():

    data = make_initial_state().model_dump()
    data["last_transition_id"] = "TRN-001"

    with pytest.raises(ValidationError):
        DigitalTwinState.model_validate(data)


def test_direct_engagement_state_reassignment_rejected():

    state = make_initial_state()

    with pytest.raises(ValidationError):
        state.engagement.engagement_points = 999


def test_engagement_and_clinical_state_remain_separate():

    state = make_initial_state()

    engagement = EngagementState(
        completed_activities=5,
        engagement_points=120,
    )

    data = state.model_dump()
    data["engagement"] = engagement.model_dump()
    data["state_version"] = 2
    data["last_transition_id"] = "TRN-001"

    expected_state = DigitalTwinState.model_validate(data)

    assert expected_state.engagement.engagement_points == 120

    assert (
        expected_state.clinical_relevant
        == state.clinical_relevant
    )
