"""Formative tests for governance and execution contracts."""

import pytest

from pydantic import TypeAdapter, ValidationError

from sa_dtag.schemas.governance import (
    ExecutionRecord,
    ExecutionResult,
    GovernanceDecision,
    GovernanceProcessingFailure,
    InboundDecisionRecord,
    LogicalPolicyID,
    OutboundDecisionRecord,
    PolicyEvaluationRecord,
    PolicyRule,
    PolicySet,
)


START = "2026-01-01T00:00:00Z"
END = "2026-01-01T01:00:00Z"


def make_rule_data():

    return {
        "rule_id": "OUT-001-R01",
        "policy_id": "POL-OUT-001",
        "policy_version": "v1",
        "direction": "OUTBOUND",
        "applicability_key": "outbound",
        "condition_key": "activity_eligible",
        "effect": "REQUIRE",
        "failure_outcome": "REJECT",
        "reason_code": "ACTIVITY_ELIGIBILITY",
    }


def make_evaluation_data():

    return {
        "rule_id": "OUT-001-R01",
        "policy_id": "POL-OUT-001",
        "policy_version": "v1",
        "effect": "REQUIRE",
        "applicability": "TRUE",
        "condition_result": "TRUE",
        "reason_code": "ACTIVITY_ELIGIBLE",
    }


def make_outbound_data():

    return {
        "decision_id": "DEC-001",
        "direction": "OUTBOUND",
        "outcome": "APPROVE",
        "binding": {
            "variant": "B1",
            "direction": "OUTBOUND",
            "request_id": "REC-001",
            "request_sha256": "a" * 64,
            "patient_id": "UC01-P001",
            "domain_id": "UC01",
            "source_id": "PERSONALIZER-001",
            "expected_state_version": 1,
            "policy_set_id": "B1-POLICIES",
            "policy_set_version": "v1",
            "policy_set_sha256": "b" * 64,
            "operations": [
                {
                    "action": "DELIVER_ACTIVITY",
                    "activity_id": "EDU-001",
                    "value_sha256": "c" * 64,
                }
            ],
        },
        "evaluated_at": START,
        "valid_until": END,
        "reason_codes": ["ACTIVITY_APPROVED"],
        "policy_evaluations": [
            make_evaluation_data()
        ],
    }


def make_inbound_data():

    data = make_outbound_data()

    data["decision_id"] = "DEC-002"
    data["direction"] = "INBOUND"
    data["outcome"] = "AUTHORIZE_UPDATE"
    data["policy_evaluations"] = []

    data["binding"].update(
        {
            "direction": "INBOUND",
            "request_id": "TRN-001",
            "source_id": "DEVICE-001",
            "event_id": "EVT-001",
            "event_content_sha256": "d" * 64,
            "operations": [
                {
                    "action": "APPEND",
                    "target": {
                        "category": "CLINICAL_RELEVANT",
                        "attribute": "observations",
                        "resource_id": "OBS-001",
                    },
                    "value_sha256": "e" * 64,
                }
            ],
        }
    )

    return data


def make_execution_data():

    return {
        "execution_id": "EXE-001",
        "direction": "INBOUND",
        "request_id": "TRN-001",
        "request_sha256": "a" * 64,
        "patient_id": "UC01-P001",
        "domain_id": "UC01",
        "decision_id": "DEC-002",
        "status": "COMMITTED",
        "executed_at": START,
        "reason_code": "STATE_COMMITTED",
        "state_version_before": 1,
        "state_version_after": 2,
    }


def test_canonical_policy_inventory():

    assert len(LogicalPolicyID) == 19


def test_valid_policy_rule():

    rule = PolicyRule(**make_rule_data())

    assert rule.policy_id.value == "POL-OUT-001"


def test_policy_direction_mismatch_rejected():

    data = make_rule_data()
    data["direction"] = "INBOUND"

    with pytest.raises(ValidationError):
        PolicyRule(**data)


def test_mandatory_requirement_needs_failure_outcome():

    data = make_rule_data()
    data["failure_outcome"] = None

    with pytest.raises(ValidationError):
        PolicyRule(**data)


def test_permit_has_no_mandatory_failure_outcome():

    data = make_rule_data()
    data["effect"] = "PERMIT"

    with pytest.raises(ValidationError):
        PolicyRule(**data)


def test_outbound_quarantine_configuration_rejected():

    data = make_rule_data()
    data["unknown_outcome"] = "QUARANTINE"

    with pytest.raises(ValidationError):
        PolicyRule(**data)


def test_multiple_rules_per_logical_policy():

    first = make_rule_data()
    second = make_rule_data()
    second["rule_id"] = "OUT-001-R02"

    policy_set = PolicySet(
        policy_set_id="B1-POLICIES",
        policy_set_version="v1",
        variant="B1",
        rules=(first, second),
    )

    assert len(policy_set.rules) == 2


def test_duplicate_rule_ids_rejected():

    rule = make_rule_data()

    with pytest.raises(ValidationError):
        PolicySet(
            policy_set_id="B1-POLICIES",
            policy_set_version="v1",
            variant="B1",
            rules=(rule, rule),
        )


def test_applicable_rule_needs_condition_result():

    data = make_evaluation_data()
    data["condition_result"] = None

    with pytest.raises(ValidationError):
        PolicyEvaluationRecord(**data)


def test_inapplicable_rule_cannot_block():

    data = make_evaluation_data()
    data["applicability"] = "FALSE"
    data["condition_result"] = None
    data["blocking_outcome"] = "REJECT"

    with pytest.raises(ValidationError):
        PolicyEvaluationRecord(**data)


def test_valid_outbound_approval():

    decision = OutboundDecisionRecord(
        **make_outbound_data()
    )

    assert decision.outcome.value == "APPROVE"


def test_approval_requires_validity_limit():

    data = make_outbound_data()
    data["valid_until"] = None

    with pytest.raises(ValidationError):
        OutboundDecisionRecord(**data)


def test_deferred_decision_cannot_grant_execution_validity():

    data = make_outbound_data()
    data["outcome"] = "DEFER"

    with pytest.raises(ValidationError):
        OutboundDecisionRecord(**data)


def test_valid_inbound_authorization():

    decision = InboundDecisionRecord(
        **make_inbound_data()
    )

    assert decision.outcome.value == "AUTHORIZE_UPDATE"


def test_inbound_decision_requires_event_digest():

    data = make_inbound_data()
    data["binding"]["event_content_sha256"] = None

    with pytest.raises(ValidationError):
        InboundDecisionRecord(**data)


def test_registry_binding_duplicate_rejected():

    data = make_outbound_data()

    reference = {
        "registry": "AUTHORIZATION",
        "record_id": "AUTH-001",
        "record_version": 1,
        "record_sha256": "f" * 64,
    }

    data["binding"]["registry_bindings"] = [
        reference,
        reference,
    ]

    with pytest.raises(ValidationError):
        OutboundDecisionRecord(**data)


def test_outbound_decision_cannot_have_quarantine_trace():

    data = make_outbound_data()

    data["policy_evaluations"][0][
        "blocking_outcome"
    ] = "QUARANTINE"

    with pytest.raises(ValidationError):
        OutboundDecisionRecord(**data)


def test_governance_decision_round_trip():

    adapter = TypeAdapter(GovernanceDecision)

    original = adapter.validate_python(make_inbound_data())

    restored = adapter.validate_json(
        original.model_dump_json()
    )

    assert original == restored


def test_valid_state_commit_record():

    record = ExecutionRecord(
        **make_execution_data()
    )

    assert record.state_version_after == 2


def test_commit_requires_decision_reference():

    data = make_execution_data()
    data["decision_id"] = None

    with pytest.raises(ValidationError):
        ExecutionRecord(**data)


def test_commit_requires_one_version_increment():

    data = make_execution_data()
    data["state_version_after"] = 3

    with pytest.raises(ValidationError):
        ExecutionRecord(**data)


def test_blocked_operation_cannot_claim_state_mutation():

    data = make_execution_data()
    data["status"] = "BLOCKED"

    with pytest.raises(ValidationError):
        ExecutionRecord(**data)


def test_outbound_execution_cannot_report_state_commit():

    data = make_execution_data()
    data["direction"] = "OUTBOUND"

    with pytest.raises(ValidationError):
        ExecutionRecord(**data)


def test_successful_execution_requires_persistence():

    record = ExecutionRecord(
        **make_execution_data()
    )

    with pytest.raises(ValidationError):
        ExecutionResult(
            record=record,
            persisted=False,
        )


def test_duplicate_returns_persisted_execution_outcome():

    record = ExecutionRecord(
        **make_execution_data()
    )

    result = ExecutionResult(
        record=record,
        persisted=True,
        replayed=True,
    )

    assert result.replayed is True
    assert result.record.execution_id == "EXE-001"


def test_unpersisted_failure_can_be_reported():

    data = make_execution_data()

    data["status"] = "COMMIT_FAILED"
    data["state_version_after"] = 1

    record = ExecutionRecord(**data)

    result = ExecutionResult(
        record=record,
        persisted=False,
    )

    assert result.persisted is False


def test_processing_failure_is_not_authorization():

    failure = GovernanceProcessingFailure(
        stage="POLICY_RESOLUTION",
        direction="INBOUND",
        request_id="TRN-001",
        reason_code="POLICY_CONFIGURATION_UNAVAILABLE",
        occurred_at=START,
    )

    assert "outcome" not in failure.model_dump()
