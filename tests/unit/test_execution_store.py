import json

from pathlib import Path
from typing import get_args

import pytest

from sa_dtag.governance.bindings import (
    build_request_binding_fields,
)

from sa_dtag.persistence.database import (
    TransactionError,
    database_connection,
)

from sa_dtag.persistence.decision_store import (
    GovernanceDecisionStore,
)

from sa_dtag.persistence.execution_store import (
    AuditStore,
    ExecutionBindingError,
    ExecutionStore,
    ProtectedExecutionError,
    build_execution_audit,
    execution_audit_id,
)

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.records import (
    RecordConflictError,
    RecordIntegrityError,
)

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.schemas.audit import AuditCategory

from sa_dtag.schemas.common import (
    Direction,
    OutboundDecision,
    PolicyEffect,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    DecisionBinding,
    ExecutionRecord,
    ExecutionStatus,
    ExperimentalVariant,
    GovernanceProcessingFailure,
    LogicalPolicyID,
    NonAuthorizingOutcome,
    OutboundDecisionRecord,
    PolicyEvaluationRecord,
)

from sa_dtag.schemas.requests import contract_digest

from sa_dtag.simulation.fixtures import (
    SIMULATION_TIME,
    generate_fixture_bundle,
)


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def bundle():

    return generate_fixture_bundle(ROOT)


@pytest.fixture
def connection(tmp_path):

    with database_connection(
        tmp_path / "execution.sqlite3"
    ) as connection:

        initialize_schema(connection)

        yield connection


@pytest.fixture
def requests(connection):

    return RequestStore(connection)


@pytest.fixture
def store(connection):

    return ExecutionStore(connection)


@pytest.fixture
def candidate(bundle):

    return bundle["recommendations.json"][0]


def make_execution(
    candidate,
    decision_id=None,
    status=ExecutionStatus.BLOCKED,
):

    return ExecutionRecord(
        execution_id=(
            f"TEST-EXEC-{candidate.candidate_id}"
        ),
        direction=Direction.OUTBOUND,
        request_id=candidate.candidate_id,
        request_sha256=contract_digest(candidate),
        patient_id=candidate.patient_id,
        domain_id=candidate.domain_id,
        decision_id=decision_id,
        status=status,
        executed_at=SIMULATION_TIME,
        reason_code="TEST_EXECUTION",
    )


def make_rejected_decision(candidate):

    binding = DecisionBinding(
        **build_request_binding_fields(candidate),
        variant=ExperimentalVariant.P1,
        policy_set_id="TEST-POLICY-SET",
        policy_set_version="v1",
        policy_set_sha256="a" * 64,
    )

    evaluation = PolicyEvaluationRecord(
        rule_id="TEST-RULE",
        policy_id=next(iter(LogicalPolicyID)),
        policy_version="v1",
        effect=PolicyEffect.REQUIRE,
        applicability=TruthValue.TRUE,
        condition_result=TruthValue.FALSE,
        blocking_outcome=NonAuthorizingOutcome.REJECT,
        reason_code="TEST_REJECTION",
    )

    return OutboundDecisionRecord(
        decision_id=(
            f"TEST-DECISION-{candidate.candidate_id}"
        ),
        direction=Direction.OUTBOUND,
        outcome=OutboundDecision.REJECT,
        binding=binding,
        evaluated_at=SIMULATION_TIME,
        reason_codes=("TEST_REJECTION",),
        policy_evaluations=(evaluation,),
    )


def make_failure():

    stage_type = (
        GovernanceProcessingFailure
        .model_fields["stage"]
        .annotation
    )

    stages = get_args(stage_type)

    if not stages:
        stages = tuple(stage_type)

    return GovernanceProcessingFailure(
        stage=stages[0],
        direction=None,
        request_id=None,
        reason_code="TEST_PROCESSING_FAILURE",
        occurred_at=SIMULATION_TIME,
    )


def test_blocked_execution_and_audit_round_trip(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    execution = make_execution(candidate)

    assert store.register(execution) is True

    assert store.get(
        execution.execution_id
    ) == execution

    assert store.count() == 1

    assert store.audits.count() == 1

    assert store.audits.get(
        execution_audit_id(execution.execution_id)
    ) == build_execution_audit(execution)


def test_execution_with_registered_decision(
    connection,
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    decision = make_rejected_decision(candidate)

    GovernanceDecisionStore(connection).register(
        decision
    )

    execution = make_execution(
        candidate,
        decision_id=decision.decision_id,
    )

    assert store.register(execution) is True

    assert store.get(
        execution.execution_id
    ) == execution


def test_execution_replay_is_idempotent(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    execution = make_execution(candidate)

    assert store.register(execution) is True

    assert store.register(execution) is False

    assert store.count() == 1

    assert store.audits.count() == 1


def test_conflicting_execution_identity(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    execution = make_execution(candidate)

    store.register(execution)

    conflict = execution.model_copy(
        update={
            "reason_code": "DIFFERENT_REASON",
        }
    )

    with pytest.raises(RecordConflictError):

        store.register(conflict)


def test_unknown_execution_request(
    store,
    candidate,
):

    with pytest.raises(
        ExecutionBindingError,
        match="request not found",
    ):

        store.register(
            make_execution(candidate)
        )


def test_execution_request_digest_mismatch(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    execution = make_execution(candidate).model_copy(
        update={
            "request_sha256": "0" * 64,
        }
    )

    with pytest.raises(
        ExecutionBindingError,
        match="digest mismatch",
    ):

        store.register(execution)


def test_execution_context_mismatch(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    execution = make_execution(candidate).model_copy(
        update={
            "patient_id": "DIFFERENT-PATIENT",
        }
    )

    with pytest.raises(
        ExecutionBindingError,
        match="context mismatch",
    ):

        store.register(execution)


def test_unknown_execution_decision(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    execution = make_execution(
        candidate,
        decision_id="UNKNOWN-DECISION",
    )

    with pytest.raises(
        ExecutionBindingError,
        match="decision not found",
    ):

        store.register(execution)


def test_execution_decision_belongs_to_other_request(
    connection,
    store,
    requests,
    candidate,
    bundle,
):

    other = bundle["recommendations.json"][1]

    requests.candidates.append(candidate)

    requests.candidates.append(other)

    decision = make_rejected_decision(other)

    GovernanceDecisionStore(connection).register(
        decision
    )

    execution = make_execution(
        candidate,
        decision_id=decision.decision_id,
    )

    with pytest.raises(
        ExecutionBindingError,
        match="decision binding mismatch",
    ):

        store.register(execution)


def test_independent_successful_delivery_rejected(
    store,
    candidate,
):

    execution = make_execution(
        candidate,
        decision_id="TEST-DECISION",
        status=ExecutionStatus.DELIVERED,
    )

    with pytest.raises(ProtectedExecutionError):

        store.register(execution)

    assert store.count() == 0


def test_independent_state_commit_rejected(
    store,
    bundle,
):

    transition = bundle["state_transitions.json"][0]

    execution = ExecutionRecord(
        execution_id="TEST-COMMIT",
        direction=Direction.INBOUND,
        request_id=transition.transition_id,
        request_sha256=contract_digest(transition),
        patient_id=transition.patient_id,
        domain_id=transition.domain_id,
        decision_id="TEST-DECISION",
        status=ExecutionStatus.COMMITTED,
        executed_at=SIMULATION_TIME,
        reason_code="TEST_COMMIT",
        state_version_before=1,
        state_version_after=2,
    )

    with pytest.raises(ProtectedExecutionError):

        store.register(execution)

    assert store.count() == 0


def test_audit_metadata_mismatch_detected(
    connection,
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    execution = make_execution(candidate)

    store.register(execution)

    connection.execute(
        """
        UPDATE audit_records
        SET direction = 'INBOUND'
        WHERE execution_id = ?
        """,
        (execution.execution_id,),
    )

    with pytest.raises(
        RecordIntegrityError,
        match="metadata mismatch",
    ):

        store.get(execution.execution_id)


def test_audit_details_tampering_detected(
    connection,
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    execution = make_execution(candidate)

    store.register(execution)

    row = connection.execute(
        """
        SELECT details_json
        FROM audit_records
        WHERE execution_id = ?
        """,
        (execution.execution_id,),
    ).fetchone()

    payload = json.loads(row["details_json"])

    payload["details"]["reason_code"] = "ALTERED"

    connection.execute(
        """
        UPDATE audit_records
        SET details_json = ?
        WHERE execution_id = ?
        """,
        (
            json.dumps(payload),
            execution.execution_id,
        ),
    )

    with pytest.raises(
        RecordIntegrityError,
        match="audit content mismatch",
    ):

        store.get(execution.execution_id)


def test_missing_execution_audit_detected(
    connection,
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    execution = make_execution(candidate)

    store.register(execution)

    connection.execute(
        """
        DELETE FROM audit_records
        WHERE execution_id = ?
        """,
        (execution.execution_id,),
    )

    with pytest.raises(
        RecordIntegrityError,
        match="audit missing",
    ):

        store.get(execution.execution_id)


def test_replay_does_not_silently_repair_missing_audit(
    connection,
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    execution = make_execution(candidate)

    store.register(execution)

    connection.execute(
        """
        DELETE FROM audit_records
        WHERE execution_id = ?
        """,
        (execution.execution_id,),
    )

    with pytest.raises(RecordIntegrityError):

        store.register(execution)

    assert store.audits.count() == 0


def test_audit_conflict_rolls_back_execution(
    store,
    requests,
    candidate,
):

    requests.candidates.append(candidate)

    execution = make_execution(candidate)

    audit_id = execution_audit_id(
        execution.execution_id
    )

    store.audits.record_processing_failure(
        audit_id,
        make_failure(),
    )

    with pytest.raises(RecordConflictError):

        store.register(execution)

    assert store.count() == 0

    assert store.audits.count() == 1


def test_early_processing_failure_persistence(
    connection,
):

    audits = AuditStore(connection)

    failure = make_failure()

    assert audits.record_processing_failure(
        "TEST-FAILURE-001",
        failure,
    ) is True

    audit = audits.get("TEST-FAILURE-001")

    assert audit.category == (
        AuditCategory.PROCESSING_FAILURE
    )

    assert audit.details == failure

    assert audit.execution_id is None

    assert audit.decision_id is None


def test_processing_failure_replay_and_conflict(
    connection,
):

    audits = AuditStore(connection)

    failure = make_failure()

    assert audits.record_processing_failure(
        "TEST-FAILURE-001",
        failure,
    ) is True

    assert audits.record_processing_failure(
        "TEST-FAILURE-001",
        failure,
    ) is False

    conflict = failure.model_copy(
        update={
            "reason_code": "DIFFERENT_FAILURE",
        }
    )

    with pytest.raises(RecordConflictError):

        audits.record_processing_failure(
            "TEST-FAILURE-001",
            conflict,
        )


def test_internal_execution_registration_requires_transaction(
    store,
    candidate,
):

    with pytest.raises(TransactionError):

        store.register_in_transaction(
            make_execution(candidate)
        )


def test_execution_and_audit_survive_reconnection(
    tmp_path,
    candidate,
):

    path = tmp_path / "persistent-executions.sqlite3"

    execution = make_execution(candidate)

    with database_connection(path) as connection:

        initialize_schema(connection)

        RequestStore(connection).candidates.append(
            candidate
        )

        ExecutionStore(connection).register(
            execution
        )

    with database_connection(path) as connection:

        store = ExecutionStore(connection)

        assert store.get(
            execution.execution_id
        ) == execution

        assert store.audits.count() == 1
