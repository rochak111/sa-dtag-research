"""Formative tests for independent source and authority contracts."""

import pytest
from pydantic import ValidationError

from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    AuthorizationScope,
    EvidenceRecord,
    SourceRecord,
    VerificationRecord,
    transition_value_digest,
)

from sa_dtag.schemas.requests import contract_digest


START = "2026-01-01T00:00:00Z"
END = "2026-01-02T00:00:00Z"


def make_source_data():

    return {
        "source_id": "DEVICE-001",
        "role": "SIMULATED_DEVICE",
        "status": "ACTIVE",
        "contexts": [
            {
                "patient_id": "UC01-P001",
                "domain_id": "UC01",
            }
        ],
        "capabilities": ["SUBMIT_FEEDBACK"],
        "allowed_feedback_kinds": ["OBSERVATION_REPORTED"],
        "allowed_actions": ["APPEND"],
        "record_version": 1,
        "registered_at": START,
    }


def make_evidence_data():

    return {
        "evidence_id": "EVD-001",
        "kind": "OBSERVATION_REFERENCE",
        "status": "AVAILABLE",
        "source_id": "DEVICE-001",
        "event_id": "EVT-001",
        "patient_id": "UC01-P001",
        "domain_id": "UC01",
        "subject_reference_id": "OBS-001",
        "event_content_sha256": "a" * 64,
        "value_sha256": "b" * 64,
        "observed_at": START,
        "recorded_at": START,
        "record_version": 1,
    }


def make_verification_data():

    evidence = EvidenceRecord(**make_evidence_data())

    return {
        "verification_id": "VER-001",
        "evidence_id": evidence.evidence_id,
        "verifier_source_id": "VERIFIER-001",
        "patient_id": evidence.patient_id,
        "domain_id": evidence.domain_id,
        "source_id": evidence.source_id,
        "event_id": evidence.event_id,
        "status": "VERIFIED",
        "evidence_record_sha256": contract_digest(evidence),
        "assessed_at": START,
        "record_version": 1,
    }


def make_authorization_data():

    return {
        "authorization_id": "AUTH-001",
        "issuer_source_id": "AUTHORITY-001",
        "subject_source_id": "DEVICE-001",
        "scope": {
            "direction": "INBOUND",
            "patient_id": "UC01-P001",
            "domain_id": "UC01",
            "action": "APPEND",
            "target": {
                "category": "CLINICAL_RELEVANT",
                "attribute": "observations",
                "resource_id": "OBS-001",
            },
            "value_sha256": "b" * 64,
            "evidence_id": "EVD-001",
        },
        "status": "ACTIVE",
        "issued_at": START,
        "valid_from": START,
        "expires_at": END,
        "record_version": 1,
    }


def test_valid_source_record():

    record = SourceRecord(**make_source_data())

    assert record.source_id == "DEVICE-001"
    assert record.role.value == "SIMULATED_DEVICE"


def test_duplicate_source_context_rejected():

    data = make_source_data()
    data["contexts"].append(data["contexts"][0])

    with pytest.raises(ValidationError):
        SourceRecord(**data)


def test_empty_source_context_rejected():

    data = make_source_data()
    data["contexts"] = []

    with pytest.raises(ValidationError):
        SourceRecord(**data)


def test_duplicate_source_capabilities_rejected():

    data = make_source_data()
    data["capabilities"] = [
        "SUBMIT_FEEDBACK",
        "SUBMIT_FEEDBACK",
    ]

    with pytest.raises(ValidationError):
        SourceRecord(**data)


def test_revoked_source_record_structurally_valid():

    data = make_source_data()
    data["status"] = "REVOKED"

    source = SourceRecord(**data)

    assert source.status.value == "REVOKED"


def test_valid_evidence_record():

    evidence = EvidenceRecord(**make_evidence_data())

    assert evidence.event_id == "EVT-001"
    assert evidence.subject_reference_id == "OBS-001"


def test_invalid_evidence_digest_rejected():

    data = make_evidence_data()
    data["event_content_sha256"] = "invalid-digest"

    with pytest.raises(ValidationError):
        EvidenceRecord(**data)


def test_unexpected_raw_clinical_data_rejected():

    data = make_evidence_data()
    data["raw_clinical_data"] = "unexpected content"

    with pytest.raises(ValidationError):
        EvidenceRecord(**data)


def test_valid_independent_verification():

    verification = VerificationRecord(
        **make_verification_data()
    )

    assert verification.status.value == "VERIFIED"
    assert verification.evidence_record_sha256 is not None


def test_verified_evidence_requires_digest():

    data = make_verification_data()
    data["evidence_record_sha256"] = None

    with pytest.raises(ValidationError):
        VerificationRecord(**data)


def test_unverified_evidence_without_digest():

    data = make_verification_data()
    data["status"] = "UNVERIFIED"
    data["evidence_record_sha256"] = None

    verification = VerificationRecord(**data)

    assert verification.evidence_record_sha256 is None


def test_mismatched_verification_context_remains_detectable():

    data = make_verification_data()
    data["patient_id"] = "UC01-P999"

    verification = VerificationRecord(**data)

    assert verification.patient_id == "UC01-P999"


def test_valid_fine_grained_authorization():

    authorization = AuthorizationRecord(
        **make_authorization_data()
    )

    assert authorization.scope.target.resource_id == "OBS-001"
    assert authorization.scope.evidence_id == "EVD-001"


def test_basic_authorization_scope_structurally_valid():

    data = make_authorization_data()

    data["scope"]["target"] = None
    data["scope"]["value_sha256"] = None
    data["scope"]["evidence_id"] = None

    authorization = AuthorizationRecord(**data)

    assert authorization.scope.target is None


def test_authorization_issuer_and_subject_are_separate():

    authorization = AuthorizationRecord(
        **make_authorization_data()
    )

    assert authorization.issuer_source_id == "AUTHORITY-001"
    assert authorization.subject_source_id == "DEVICE-001"


def test_invalid_authorization_validity_interval_rejected():

    data = make_authorization_data()
    data["expires_at"] = START

    with pytest.raises(ValidationError):
        AuthorizationRecord(**data)


def test_authorization_cannot_predate_issuance():

    data = make_authorization_data()
    data["valid_from"] = "2025-12-31T00:00:00Z"

    with pytest.raises(ValidationError):
        AuthorizationRecord(**data)


def test_revoked_authorization_requires_timestamp():

    data = make_authorization_data()
    data["status"] = "REVOKED"

    with pytest.raises(ValidationError):
        AuthorizationRecord(**data)


def test_revoked_authorization_record_preserved():

    data = make_authorization_data()
    data["status"] = "REVOKED"
    data["revoked_at"] = "2026-01-01T12:00:00Z"

    authorization = AuthorizationRecord(**data)

    assert authorization.status.value == "REVOKED"
    assert authorization.revoked_at is not None


def test_outbound_scope_cannot_use_inbound_action():

    with pytest.raises(ValidationError):
        AuthorizationScope(
            direction="OUTBOUND",
            patient_id="UC01-P001",
            domain_id="UC01",
            action="APPEND",
        )


def test_changed_transition_value_changes_digest():

    assert (
        transition_value_digest(20)
        != transition_value_digest(200)
    )


def test_boolean_and_integer_value_digests_are_distinct():

    assert (
        transition_value_digest(True)
        != transition_value_digest(1)
    )
