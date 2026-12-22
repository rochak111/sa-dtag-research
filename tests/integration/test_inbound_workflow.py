"""Formative end-to-end verification of inbound governance."""

import json

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sa_dtag.governance.decision_service import (
    DecisionRegistrationError,
    DecisionRegistrationStatus,
)

from sa_dtag.governance.policy_loader import load_policy_set

from sa_dtag.interaction.inbound_workflow import (
    InboundWorkflowService,
)

from sa_dtag.persistence.database import (
    connect_database,
    write_transaction,
)

from sa_dtag.persistence.execution_store import (
    AuditStore,
    ExecutionStore,
    execution_audit_id,
)

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    EvidenceRecord,
    SourceRecord,
    VerificationRecord,
    VerificationStatus,
)

from sa_dtag.schemas.common import InboundDecision

from sa_dtag.schemas.governance import (
    ExecutionStatus,
    ExperimentalVariant,
)

from sa_dtag.schemas.requests import FeedbackEvent

from sa_dtag.schemas.state import DigitalTwinState

from sa_dtag.simulation.configuration import (
    load_domain_configuration,
)


from sa_dtag.governance.decision_service import (
    GovernanceDecisionService,
)

from sa_dtag.interaction.delivery_coordinator import (
    DeliveryCoordinator,
)

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.schemas.authority import (
    AuthorizationScope,
    AuthorizationStatus,
    EvidenceKind,
    EvidenceStatus,
    OperationAction,
    transition_value_digest,
)

from sa_dtag.schemas.common import (
    Direction,
    OutboundDecision,
    StateCategory,
)

from sa_dtag.schemas.requests import (
    ActivityFeedbackPayload,
    EvidenceClaims,
    PermissionFeedbackPayload,
    PermissionValue,
    RecommendationCandidate,
    RestrictionFeedbackPayload,
    RestrictionValue,
    StateTarget,
    contract_digest,
    feedback_content_digest,
)

from sa_dtag.schemas.state import PermissionStatus


ROOT = Path(__file__).resolve().parents[2]

DATASET = ROOT / "datasets/synthetic/generated/v1"

NOW = datetime(
    2026, 1, 1, 12, 0,
    tzinfo=timezone.utc,
)


def records(filename, model):

    return [
        model.model_validate(item)
        for item in json.loads(
            (DATASET / filename).read_text(
                encoding="utf-8"
            )
        )
    ]


def policy_provider(variant, domain_id):

    return load_policy_set(ROOT, variant)


def configuration_provider(domain_id):

    return load_domain_configuration(
        ROOT / "configs/domains"
        / f"{domain_id.lower()}.yaml",

        ROOT / "configs/domains/shared_feedback_v1.yaml",
    )


@pytest.fixture(params=["UC01", "UC02"])
def domain_id(request):

    return request.param


@pytest.fixture(params=list(ExperimentalVariant))
def variant(request):

    return request.param


@pytest.fixture
def connection(tmp_path):

    db = connect_database(
        tmp_path / "inbound_workflow.sqlite3"
    )

    initialize_schema(db)

    registries = RegistryStore(db)

    try:

        with write_transaction(db):

            for filename, model, repository in (
                (
                    "sources.json",
                    SourceRecord,
                    registries.sources,
                ),
                (
                    "authorizations.json",
                    AuthorizationRecord,
                    registries.authorizations,
                ),
                (
                    "evidence.json",
                    EvidenceRecord,
                    registries.evidence,
                ),
                (
                    "verification.json",
                    VerificationRecord,
                    registries.verification,
                ),
            ):

                for record in records(filename, model):

                    repository.append_in_transaction(
                        record
                    )

        states = DigitalTwinStateStore(db)

        for state in records(
            "initial_states.json",
            DigitalTwinState,
        ):

            states.initialize(state)

        yield db

    finally:

        db.close()


@pytest.fixture
def workflow(connection):

    return InboundWorkflowService(
        connection,
        policy_provider,
        configuration_provider,
    )


def event_for(domain_id, suffix):

    return next(
        event

        for event in records(
            "feedback_events.json",
            FeedbackEvent,
        )

        if event.event_id
        == f"{domain_id}-P001-EVT-{suffix}"
    )


def current_state(connection, domain_id):

    return DigitalTwinStateStore(
        connection
    ).get_current(
        f"{domain_id}-P001",
        domain_id,
    )


def count(connection, table):

    allowed = {
        "governance_decisions",
        "execution_records",
        "committed_transitions",
        "audit_records",
    }

    assert table in allowed

    return connection.execute(
        f"SELECT COUNT(*) FROM {table}"
    ).fetchone()[0]


def assert_execution_audit(connection, result):

    execution = result.execution.record

    assert result.execution.persisted

    assert ExecutionStore(connection).get(
        execution.execution_id
    ) == execution

    audit = AuditStore(connection).get(
        execution_audit_id(
            execution.execution_id
        )
    )

    assert audit is not None

    assert audit.execution_id == (
        execution.execution_id
    )

    assert audit.details.status == (
        execution.status
    )


def test_completion_workflow(
    connection,
    workflow,
    domain_id,
    variant,
):

    before = current_state(
        connection,
        domain_id,
    )

    result = workflow.run(
        event_for(domain_id, "COMPLETION"),
        variant,
        NOW,
    )

    assert result.ingestion.event_inserted

    assert result.ingestion.transition_inserted

    assert result.decision.outcome == (
        InboundDecision.AUTHORIZE_UPDATE
    )

    assert result.execution.record.status == (
        ExecutionStatus.COMMITTED
    )

    after = current_state(
        connection,
        domain_id,
    )

    assert after.state_version == (
        before.state_version + 1
    )

    assert after.engagement.completed_activities == (
        before.engagement.completed_activities + 1
    )

    assert after.engagement.engagement_points == (
        before.engagement.engagement_points + 20
    )

    assert after.clinical_relevant == (
        before.clinical_relevant
    )

    assert after.profile == before.profile

    assert count(
        connection,
        "committed_transitions",
    ) == 1

    assert_execution_audit(connection, result)


def test_observation_workflow(
    connection,
    workflow,
    domain_id,
    variant,
):

    before = current_state(
        connection,
        domain_id,
    )

    result = workflow.run(
        event_for(domain_id, "OBS"),
        variant,
        NOW,
    )

    assert result.decision.outcome == (
        InboundDecision.AUTHORIZE_UPDATE
    )

    assert result.execution.record.status == (
        ExecutionStatus.COMMITTED
    )

    after = current_state(
        connection,
        domain_id,
    )

    assert after.state_version == (
        before.state_version + 1
    )

    assert after.engagement == before.engagement

    assert after.profile == before.profile

    observations = (
        after.clinical_relevant.observations
    )

    assert len(observations) == (
        len(before.clinical_relevant.observations) + 1
    )

    assert observations[-1].observation_id == (
        f"{domain_id}-P001-OBS-001"
    )

    assert observations[-1].decision_id == (
        result.decision.decision_id
    )

    assert after.clinical_relevant.permissions == (
        before.clinical_relevant.permissions
    )

    assert after.clinical_relevant.restrictions == (
        before.clinical_relevant.restrictions
    )

    assert_execution_audit(connection, result)


def test_exact_feedback_replay(
    connection,
    workflow,
    domain_id,
    variant,
):

    event = event_for(
        domain_id,
        "COMPLETION",
    )

    first = workflow.run(
        event,
        variant,
        NOW,
    )

    after_first = current_state(
        connection,
        domain_id,
    )

    replay_time = NOW + timedelta(hours=2)

    repeated = event.model_copy(
        update={
            "received_at": replay_time,
        }
    )

    second = workflow.run(
        repeated,
        variant,
        replay_time,
    )

    assert second.registration.status == (
        DecisionRegistrationStatus.COMMITTED_REPLAY
    )

    assert second.decision is None

    assert second.execution.replayed

    assert second.execution.record == (
        first.execution.record
    )

    assert second.transition == first.transition

    assert not second.ingestion.event_inserted

    assert not second.ingestion.transition_inserted

    assert current_state(
        connection,
        domain_id,
    ) == after_first

    for table in (
        "governance_decisions",
        "execution_records",
        "committed_transitions",
        "audit_records",
    ):

        assert count(connection, table) == 1


@pytest.mark.parametrize(
    "verification_status",
    [
        VerificationStatus.INVALID,
        VerificationStatus.UNVERIFIED,
    ],
)
def test_enhanced_verification_enforcement(
    connection,
    workflow,
    domain_id,
    variant,
    verification_status,
):

    repository = RegistryStore(
        connection
    ).verification

    verification = repository.get_latest(
        f"{domain_id}-P001-VER-001"
    )

    repository.append(
        verification.model_copy(
            update={
                "record_version":
                    verification.record_version + 1,

                "status": verification_status,
            }
        )
    )

    before = current_state(
        connection,
        domain_id,
    )

    result = workflow.run(
        event_for(domain_id, "OBS"),
        variant,
        NOW,
    )

    if variant == ExperimentalVariant.P1:

        expected = (
            InboundDecision.REJECT

            if verification_status
            == VerificationStatus.INVALID

            else InboundDecision.QUARANTINE
        )

        assert result.decision.outcome == expected

        assert result.execution.record.status == (
            ExecutionStatus.BLOCKED
        )

        assert current_state(
            connection,
            domain_id,
        ) == before

        assert count(
            connection,
            "committed_transitions",
        ) == 0

    else:

        # B1 retains shared authorization and safety
        # checks but does not apply contextual
        # verification rules added by P1.

        assert result.decision.outcome == (
            InboundDecision.AUTHORIZE_UPDATE
        )

        assert result.execution.record.status == (
            ExecutionStatus.COMMITTED
        )

        assert current_state(
            connection,
            domain_id,
        ).state_version == (
            before.state_version + 1
        )

    assert_execution_audit(connection, result)


def test_unknown_source_blocked(
    connection,
    workflow,
    domain_id,
    variant,
):

    before = current_state(
        connection,
        domain_id,
    )

    event = event_for(
        domain_id,
        "COMPLETION",
    ).model_copy(
        update={
            "source_id": "UNKNOWN-SOURCE",
        }
    )

    result = workflow.run(
        event,
        variant,
        NOW,
    )

    assert result.decision.outcome != (
        InboundDecision.AUTHORIZE_UPDATE
    )

    assert result.execution.record.status == (
        ExecutionStatus.BLOCKED
    )

    assert current_state(
        connection,
        domain_id,
    ) == before

    assert count(
        connection,
        "committed_transitions",
    ) == 0

    assert_execution_audit(connection, result)


def test_classification_failure_stops_workflow(
    connection,
    workflow,
    domain_id,
    variant,
):

    before = current_state(
        connection,
        domain_id,
    )

    event = event_for(
        domain_id,
        "COMPLETION",
    )

    event = event.model_copy(
        update={
            "payload": event.payload.model_copy(
                update={
                    "activity_id":
                        "UNKNOWN-ACTIVITY",
                }
            ),
        }
    )

    result = workflow.run(
        event,
        variant,
        NOW,
    )

    assert result.ingestion.failure is not None

    assert result.ingestion.failure_audit_id

    assert result.transition is None

    assert result.registration is None

    assert result.execution is None

    assert count(
        connection,
        "governance_decisions",
    ) == 0

    assert count(
        connection,
        "execution_records",
    ) == 0

    assert count(
        connection,
        "committed_transitions",
    ) == 0

    assert current_state(
        connection,
        domain_id,
    ) == before


def test_expired_decision_cannot_commit(
    connection,
    workflow,
    domain_id,
    variant,
):

    before = current_state(
        connection,
        domain_id,
    )

    result = workflow.run(
        event_for(domain_id, "COMPLETION"),
        variant,
        NOW,
        applied_at=NOW + timedelta(seconds=900),
    )

    assert result.decision.outcome == (
        InboundDecision.AUTHORIZE_UPDATE
    )

    assert result.execution.record.status == (
        ExecutionStatus.REEVALUATION_REQUIRED
    )

    assert current_state(
        connection,
        domain_id,
    ) == before

    assert count(
        connection,
        "committed_transitions",
    ) == 0

    assert_execution_audit(connection, result)


def test_commit_failure_remains_non_authorizing(
    connection,
    workflow,
    domain_id,
    variant,
    monkeypatch,
):

    before = current_state(
        connection,
        domain_id,
    )

    def fail(*args, **kwargs):

        raise RuntimeError(
            "Simulated commit processing failure"
        )

    monkeypatch.setattr(
        workflow.coordinator,
        "_persist_commit_record",
        fail,
    )

    result = workflow.run(
        event_for(domain_id, "COMPLETION"),
        variant,
        NOW,
    )

    assert result.execution.record.status == (
        ExecutionStatus.COMMIT_FAILED
    )

    assert current_state(
        connection,
        domain_id,
    ) == before

    assert count(
        connection,
        "committed_transitions",
    ) == 0

    assert count(
        connection,
        "execution_records",
    ) == 1

    assert_execution_audit(connection, result)


def test_cross_variant_replay_rejected(
    connection,
    workflow,
    domain_id,
):

    event = event_for(
        domain_id,
        "COMPLETION",
    )

    first = workflow.run(
        event,
        ExperimentalVariant.B1,
        NOW,
    )

    assert first.execution.record.status == (
        ExecutionStatus.COMMITTED
    )

    after = current_state(
        connection,
        domain_id,
    )

    with pytest.raises(DecisionRegistrationError):

        workflow.run(
            event,
            ExperimentalVariant.P1,
            NOW + timedelta(seconds=1),
        )

    assert current_state(
        connection,
        domain_id,
    ) == after

    assert count(
        connection,
        "committed_transitions",
    ) == 1


def restricted_feedback_fixture(
    connection,
    domain_id,
    kind,
    authorization_mode="valid",
):
    """
    Establish controlled synthetic registry records separately
    from the feedback ingestion implementation.
    """

    patient_id = f"{domain_id}-P001"
    source_id = f"{domain_id}-AUTHORITY"

    prefix = f"{patient_id}-FORMATIVE-{kind}"

    if kind == "PERMISSION":

        permission_id = f"{patient_id}-PERM-001"
        activity_id = f"{domain_id}-REM-001"

        payload = PermissionFeedbackPayload(
            kind="PERMISSION_CHANGE_REQUEST",
            permission_id=permission_id,
            activity_id=activity_id,
            requested_status=PermissionStatus.REVOKED,
        )

        target = StateTarget(
            category=StateCategory.CLINICAL_RELEVANT,
            attribute="permissions",
            resource_id=permission_id,
        )

        value = PermissionValue(
            kind="PERMISSION_REFERENCE",
            permission_id=permission_id,
            activity_id=activity_id,
            status=PermissionStatus.REVOKED,
        )

        evidence_kind = EvidenceKind.PERMISSION_REFERENCE

    elif kind == "RESTRICTION":

        restriction_id = f"{patient_id}-RESTRICTION-001"

        payload = RestrictionFeedbackPayload(
            kind="RESTRICTION_CHANGE_REQUEST",
            restriction_id=restriction_id,
        )

        target = StateTarget(
            category=StateCategory.CLINICAL_RELEVANT,
            attribute="restrictions",
            resource_id=restriction_id,
        )

        value = RestrictionValue(
            kind="RESTRICTION_REFERENCE",
            restriction_id=restriction_id,
        )

        evidence_kind = EvidenceKind.RESTRICTION_REFERENCE

    else:

        raise ValueError("Unsupported formative feedback kind.")

    event = FeedbackEvent(
        event_id=f"{prefix}-EVT",
        source_id=source_id,
        patient_id=patient_id,
        domain_id=domain_id,
        occurred_at=NOW - timedelta(minutes=5),
        received_at=NOW,
        payload=payload,
        claims=EvidenceClaims(
            evidence_id=f"{prefix}-EVD",
            verification_id=f"{prefix}-VER",
            authorization_id=f"{prefix}-AUTH",
        ),
    )

    evidence = EvidenceRecord(
        evidence_id=event.claims.evidence_id,
        kind=evidence_kind,
        status=EvidenceStatus.AVAILABLE,
        source_id=source_id,
        event_id=event.event_id,
        patient_id=patient_id,
        domain_id=domain_id,
        subject_reference_id=target.resource_id,
        event_content_sha256=feedback_content_digest(event),
        value_sha256=transition_value_digest(value),
        observed_at=event.occurred_at,
        recorded_at=NOW - timedelta(minutes=3),
        record_version=1,
    )

    verification = VerificationRecord(
        verification_id=event.claims.verification_id,
        evidence_id=evidence.evidence_id,
        verifier_source_id=f"{domain_id}-VERIFIER",
        patient_id=patient_id,
        domain_id=domain_id,
        source_id=source_id,
        event_id=event.event_id,
        status=VerificationStatus.VERIFIED,
        evidence_record_sha256=contract_digest(evidence),
        assessed_at=NOW - timedelta(minutes=2),
        record_version=1,
    )

    value_digest = transition_value_digest(value)

    if authorization_mode == "wrong_scope":

        value_digest = "f" * 64

    revoked = authorization_mode == "revoked"

    authorization = AuthorizationRecord(
        authorization_id=event.claims.authorization_id,
        issuer_source_id=source_id,
        subject_source_id=source_id,
        scope=AuthorizationScope(
            direction=Direction.INBOUND,
            patient_id=patient_id,
            domain_id=domain_id,
            action=OperationAction.UPSERT,
            target=target,
            value_sha256=value_digest,
            evidence_id=evidence.evidence_id,
        ),
        status=(
            AuthorizationStatus.REVOKED
            if revoked
            else AuthorizationStatus.ACTIVE
        ),
        issued_at=NOW - timedelta(minutes=1),
        valid_from=NOW - timedelta(minutes=1),
        expires_at=NOW + timedelta(hours=1),
        revoked_at=NOW if revoked else None,
        record_version=1,
    )

    registries = RegistryStore(connection)

    with write_transaction(connection):

        registries.evidence.append_in_transaction(
            evidence
        )

        registries.verification.append_in_transaction(
            verification
        )

        registries.authorizations.append_in_transaction(
            authorization
        )

    return event, target, value


@pytest.mark.parametrize(
    "kind",
    ["PERMISSION", "RESTRICTION"],
)
def test_restricted_feedback_bidirectional_workflow(
    connection,
    workflow,
    domain_id,
    variant,
    kind,
):

    before = current_state(
        connection,
        domain_id,
    )

    governance = GovernanceDecisionService(
        connection,
        policy_provider,
        configuration_provider,
    )

    delivery = DeliveryCoordinator(
        connection,
        policy_provider,
        configuration_provider,
    )

    requests = RequestStore(connection)

    candidate = next(
        candidate

        for candidate in records(
            "recommendations.json",
            RecommendationCandidate,
        )

        if candidate.patient_id == f"{domain_id}-P001"

        and candidate.activity.activity_id
        == f"{domain_id}-REM-001"
    )

    requests.candidates.append(candidate)

    original = governance.generate_and_register(
        candidate,
        variant,
        NOW,
    )

    assert original.decision.outcome == (
        OutboundDecision.APPROVE
    )

    event, target, value = restricted_feedback_fixture(
        connection,
        domain_id,
        kind,
    )

    result = workflow.run(
        event,
        variant,
        NOW,
    )

    assert result.decision.outcome == (
        InboundDecision.AUTHORIZE_UPDATE
    )

    assert result.execution.record.status == (
        ExecutionStatus.COMMITTED
    )

    assert result.transition.operations[0].target == target

    assert result.transition.operations[0].value == value

    after = current_state(
        connection,
        domain_id,
    )

    assert after.state_version == (
        before.state_version + 1
    )

    assert after.profile == before.profile

    assert after.engagement == before.engagement

    assert after.clinical_relevant.observations == (
        before.clinical_relevant.observations
    )

    if kind == "PERMISSION":

        permissions = after.clinical_relevant.permissions

        assert len(permissions) == len(
            before.clinical_relevant.permissions
        )

        reference = next(
            permission
            for permission in permissions

            if permission.permission_id
            == target.resource_id
        )

        assert reference.status == PermissionStatus.REVOKED

        assert reference.decision_id == (
            result.decision.decision_id
        )

        assert reference.authorization_id == (
            event.claims.authorization_id
        )

        assert after.clinical_relevant.restrictions == (
            before.clinical_relevant.restrictions
        )

        expected_outbound = OutboundDecision.REJECT

    else:

        restrictions = after.clinical_relevant.restrictions

        assert len(restrictions) == (
            len(before.clinical_relevant.restrictions) + 1
        )

        reference = next(
            restriction
            for restriction in restrictions

            if restriction.restriction_id
            == target.resource_id
        )

        assert reference.decision_id == (
            result.decision.decision_id
        )

        assert reference.authorization_id == (
            event.claims.authorization_id
        )

        assert after.clinical_relevant.permissions == (
            before.clinical_relevant.permissions
        )

        # Restriction applicability is not independently
        # established by the reference-only state schema.

        expected_outbound = OutboundDecision.DEFER

    later = NOW + timedelta(seconds=1)

    stale_delivery = delivery.deliver(
        candidate,
        original.decision.decision_id,
        later,
    )

    assert stale_delivery.record.status == (
        ExecutionStatus.REEVALUATION_REQUIRED
    )

    assert stale_delivery.persisted

    fresh_candidate = candidate.model_copy(
        update={
            "candidate_id":
                f"{candidate.candidate_id}-AFTER",

            "expected_state_version":
                after.state_version,

            "created_at": later,
        }
    )

    requests.candidates.append(fresh_candidate)

    fresh = governance.generate_and_register(
        fresh_candidate,
        variant,
        later,
    )

    assert fresh.decision.outcome == expected_outbound

    blocked = delivery.deliver(
        fresh_candidate,
        fresh.decision.decision_id,
        later,
    )

    assert blocked.record.status == (
        ExecutionStatus.BLOCKED
    )

    assert blocked.persisted

    assert current_state(
        connection,
        domain_id,
    ) == after

    assert_execution_audit(connection, result)

    assert count(
        connection,
        "committed_transitions",
    ) == 1

    delivered = connection.execute(
        """
        SELECT COUNT(*)
        FROM execution_records
        WHERE status = 'DELIVERED'
        """
    ).fetchone()[0]

    assert delivered == 0


@pytest.mark.parametrize(
    "kind",
    ["PERMISSION", "RESTRICTION"],
)
def test_revoked_restricted_authorization(
    connection,
    workflow,
    domain_id,
    variant,
    kind,
):

    before = current_state(
        connection,
        domain_id,
    )

    event, _, _ = restricted_feedback_fixture(
        connection,
        domain_id,
        kind,
        authorization_mode="revoked",
    )

    result = workflow.run(
        event,
        variant,
        NOW,
    )

    assert result.decision.outcome == (
        InboundDecision.REJECT
    )

    assert result.execution.record.status == (
        ExecutionStatus.BLOCKED
    )

    assert current_state(
        connection,
        domain_id,
    ) == before

    assert count(
        connection,
        "committed_transitions",
    ) == 0

    assert_execution_audit(connection, result)


@pytest.mark.parametrize(
    "kind",
    ["PERMISSION", "RESTRICTION"],
)
def test_restricted_exact_scope_enforcement(
    connection,
    workflow,
    domain_id,
    variant,
    kind,
):

    before = current_state(
        connection,
        domain_id,
    )

    event, _, _ = restricted_feedback_fixture(
        connection,
        domain_id,
        kind,
        authorization_mode="wrong_scope",
    )

    result = workflow.run(
        event,
        variant,
        NOW,
    )

    if variant == ExperimentalVariant.P1:

        assert result.decision.outcome == (
            InboundDecision.REJECT
        )

        assert result.execution.record.status == (
            ExecutionStatus.BLOCKED
        )

        assert current_state(
            connection,
            domain_id,
        ) == before

        assert count(
            connection,
            "committed_transitions",
        ) == 0

    else:

        # The baseline enforces shared basic authorization.
        # Exact value-digest scope is an additional P1 rule.

        assert result.decision.outcome == (
            InboundDecision.AUTHORIZE_UPDATE
        )

        assert result.execution.record.status == (
            ExecutionStatus.COMMITTED
        )

        assert current_state(
            connection,
            domain_id,
        ).state_version == (
            before.state_version + 1
        )

        assert count(
            connection,
            "committed_transitions",
        ) == 1

    assert_execution_audit(connection, result)


def test_self_reported_completion_workflow(
    connection,
    workflow,
    domain_id,
    variant,
):

    before = current_state(
        connection,
        domain_id,
    )

    original = event_for(
        domain_id,
        "COMPLETION",
    )

    event = original.model_copy(
        update={
            "event_id":
                f"{domain_id}-P001-EVT-SELF-REPORTED",

            "payload": ActivityFeedbackPayload(
                kind="SELF_REPORTED_COMPLETION",
                activity_id=f"{domain_id}-REF-001",
            ),
        }
    )

    result = workflow.run(
        event,
        variant,
        NOW,
    )

    assert result.decision.outcome == (
        InboundDecision.AUTHORIZE_UPDATE
    )

    assert result.execution.record.status == (
        ExecutionStatus.COMMITTED
    )

    after = current_state(
        connection,
        domain_id,
    )

    assert after.state_version == (
        before.state_version + 1
    )

    assert after.engagement.completed_activities == (
        before.engagement.completed_activities + 1
    )

    assert after.engagement.engagement_points == (
        before.engagement.engagement_points + 5
    )

    assert after.clinical_relevant == (
        before.clinical_relevant
    )

    assert after.profile == before.profile

    assert_execution_audit(connection, result)
