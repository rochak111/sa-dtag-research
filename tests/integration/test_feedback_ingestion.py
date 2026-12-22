"""Formative verification of feedback ingestion."""

import json

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sa_dtag.ingestion.feedback_ingestion import (
    FeedbackClassificationError,
    FeedbackIngestionService,
    classify_feedback,
    transition_identity,
)

from sa_dtag.persistence.database import (
    connect_database,
    write_transaction,
)

from sa_dtag.persistence.execution_store import AuditStore
from sa_dtag.persistence.migrations import initialize_schema
from sa_dtag.persistence.records import RecordConflictError
from sa_dtag.persistence.request_store import RequestStore
from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.schemas.common import Direction, StateCategory
from sa_dtag.schemas.governance import FailureStage

from sa_dtag.schemas.requests import (
    EvidenceClaims,
    FeedbackEvent,
    StateTransition,
)

from sa_dtag.schemas.state import (
    DigitalTwinState,
    ParticipationKind,
)

from sa_dtag.simulation.configuration import (
    load_domain_configuration,
)


ROOT = Path(__file__).resolve().parents[2]

DATASET = ROOT / "datasets/synthetic/generated/v1"

NOW = datetime(
    2026, 1, 1, 12,
    tzinfo=timezone.utc,
)


@pytest.fixture(params=["UC01", "UC02"])
def domain_id(request):

    return request.param


def configuration_provider(domain_id):

    return load_domain_configuration(
        ROOT / "configs/domains" / f"{domain_id.lower()}.yaml",
        ROOT / "configs/domains/shared_feedback_v1.yaml",
    )


def read_records(filename, model):

    return [
        model.model_validate(record)
        for record in json.loads(
            (DATASET / filename).read_text()
        )
    ]


@pytest.fixture
def connection(tmp_path):

    conn = connect_database(
        tmp_path / "ingestion.sqlite3"
    )

    initialize_schema(conn)

    try:

        for state in read_records(
            "initial_states.json",
            DigitalTwinState,
        ):

            DigitalTwinStateStore(conn).initialize(state)

        yield conn

    finally:

        conn.close()


@pytest.fixture
def ingress(connection):

    return FeedbackIngestionService(
        connection,
        configuration_provider,
    )


def make_event(
    domain_id,
    kind="ACTIVITY_COMPLETION",
    claims=None,
):

    patient = f"{domain_id}-P001"

    payload = {"kind": kind}

    source = f"{patient}-PATIENT"

    if kind == "ACTIVITY_COMPLETION":

        payload["activity_id"] = f"{domain_id}-EDU-001"

    elif kind == "SELF_REPORTED_COMPLETION":

        payload["activity_id"] = f"{domain_id}-REF-001"

    elif kind == "OBSERVATION_REPORTED":

        source = f"{patient}-DEVICE"

        payload["observation_id"] = f"{patient}-OBS-NEW"

    elif kind == "PERMISSION_CHANGE_REQUEST":

        source = f"{domain_id}-AUTHORITY"

        payload.update(
            permission_id=f"{patient}-PERM-NEW",
            activity_id=f"{domain_id}-REM-001",
            requested_status="ACTIVE",
        )

    elif kind == "RESTRICTION_CHANGE_REQUEST":

        source = f"{domain_id}-AUTHORITY"

        payload["restriction_id"] = f"{patient}-RESTR-NEW"

    else:

        raise AssertionError(kind)

    return FeedbackEvent(
        event_id=f"{patient}-EVT-NEW",
        source_id=source,
        patient_id=patient,
        domain_id=domain_id,
        occurred_at=NOW - timedelta(seconds=10),
        received_at=NOW,
        payload=payload,
        claims=claims or EvidenceClaims(),
    )


@pytest.mark.parametrize(
    "kind, attribute, action",
    [
        ("ACTIVITY_COMPLETION", "participation_history", "APPEND"),
        ("SELF_REPORTED_COMPLETION", "participation_history", "APPEND"),
        ("OBSERVATION_REPORTED", "observations", "APPEND"),
        ("PERMISSION_CHANGE_REQUEST", "permissions", "UPSERT"),
        ("RESTRICTION_CHANGE_REQUEST", "restrictions", "UPSERT"),
    ],
)
def test_all_feedback_kinds(
    domain_id, kind, attribute, action,
):

    claims = EvidenceClaims(
        authorization_id="UNTRUSTED-AUTH",
        evidence_id="UNTRUSTED-EVIDENCE",
        verification_id="UNTRUSTED-VERIFICATION",
    )

    event = make_event(
        domain_id,
        kind,
        claims,
    )

    configuration = configuration_provider(domain_id)

    proposal = classify_feedback(
        event,
        configuration,
        expected_state_version=2,
        requested_at=NOW,
    )

    assert proposal.transition_id == transition_identity(event)

    assert proposal.event_id == event.event_id
    assert proposal.source_id == event.source_id
    assert proposal.patient_id == event.patient_id
    assert proposal.domain_id == domain_id

    assert proposal.expected_state_version == 2

    assert proposal.requested_at == NOW

    op = next(
        item
        for item in proposal.operations
        if item.target.attribute == attribute
    )

    assert op.action == action

    if kind in {
        "ACTIVITY_COMPLETION",
        "SELF_REPORTED_COMPLETION",
    }:

        assert len(proposal.operations) == 3

        assert all(
            item.target.category == StateCategory.ENGAGEMENT
            for item in proposal.operations
        )

        assert all(
            item.claims == EvidenceClaims()
            for item in proposal.operations
        )

        by_attribute = {
            item.target.attribute: item
            for item in proposal.operations
        }

        assert by_attribute[
            "completed_activities"
        ].value == 1

        activity = next(
            item
            for item in configuration.domain.activities
            if item.activity_id == event.payload.activity_id
        )

        assert by_attribute[
            "engagement_points"
        ].value == activity.reward_points

        assert op.target.resource_id == event.event_id

        assert op.value.activity_id == event.payload.activity_id

        assert op.value.recorded_at == event.occurred_at

        assert op.value.participation_kind == (
            ParticipationKind.COMPLETION
            if kind == "ACTIVITY_COMPLETION"
            else ParticipationKind.SELF_REPORTED_COMPLETION
        )

    else:

        assert len(proposal.operations) == 1

        assert op.target.category == StateCategory.CLINICAL_RELEVANT

        assert op.claims == claims

        if kind == "OBSERVATION_REPORTED":

            assert op.target.resource_id == event.payload.observation_id

            assert op.value.observed_at == event.occurred_at

        elif kind == "PERMISSION_CHANGE_REQUEST":

            assert op.target.resource_id == event.payload.permission_id

            assert op.value.activity_id == event.payload.activity_id

            assert op.value.status == event.payload.requested_status

        else:

            assert op.target.resource_id == event.payload.restriction_id

            assert op.value.restriction_id == event.payload.restriction_id


def test_existing_fixture_operation_equivalence(domain_id):

    events = read_records(
        "feedback_events.json",
        FeedbackEvent,
    )

    transitions = read_records(
        "state_transitions.json",
        StateTransition,
    )

    for event in events:

        if event.domain_id != domain_id:
            continue

        original = next(
            item
            for item in transitions
            if item.source_id == event.source_id
            and item.event_id == event.event_id
        )

        proposal = classify_feedback(
            event,
            configuration_provider(domain_id),
            expected_state_version=original.expected_state_version,
            requested_at=original.requested_at,
        )

        assert proposal.operations == original.operations


def test_ingestion_persists_only_raw_input_and_proposal(
    connection, ingress, domain_id,
):

    event = make_event(domain_id)

    states = DigitalTwinStateStore(connection)

    before = states.get_current(
        event.patient_id,
        domain_id,
    )

    result = ingress.ingest(event, NOW)

    assert result.event_inserted
    assert result.transition_inserted
    assert result.failure is None

    assert result.event == event

    assert result.transition.expected_state_version == (
        before.state_version
    )

    requests = RequestStore(connection)

    assert requests.feedback.get(
        event.source_id,
        event.event_id,
    ) == event

    assert requests.transitions.get(
        result.transition.transition_id
    ) == result.transition

    assert states.get_current(
        event.patient_id,
        domain_id,
    ) == before

    for table in (
        "governance_decisions",
        "execution_records",
        "committed_transitions",
    ):

        assert connection.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0] == 0


def test_repeat_reception_reuses_original_proposal(
    connection, ingress, domain_id,
):

    event = make_event(domain_id)

    first = ingress.ingest(event, NOW)

    later = NOW + timedelta(minutes=1)

    repeated = event.model_copy(
        update={"received_at": later}
    )

    second = ingress.ingest(repeated, later)

    assert not second.event_inserted
    assert not second.transition_inserted

    assert second.event == first.event
    assert second.transition == first.transition

    requests = RequestStore(connection)

    assert requests.feedback.count() == 1
    assert requests.transitions.count() == 1


def test_conflicting_event_identity_rejected(
    connection, ingress, domain_id,
):

    event = make_event(domain_id)

    original = ingress.ingest(event, NOW)

    conflict = event.model_copy(
        update={
            "occurred_at": NOW - timedelta(minutes=1),
        }
    )

    with pytest.raises(RecordConflictError):

        ingress.ingest(conflict, NOW)

    requests = RequestStore(connection)

    assert requests.feedback.get(
        event.source_id,
        event.event_id,
    ) == original.event

    assert requests.transitions.count() == 1


def test_unknown_activity_retains_raw_feedback_and_audits_failure(
    connection, ingress, domain_id,
):

    event = make_event(domain_id)

    payload = event.payload.model_copy(
        update={"activity_id": "UNKNOWN-ACTIVITY"}
    )

    event = event.model_copy(
        update={"payload": payload}
    )

    result = ingress.ingest(event, NOW)

    assert result.event_inserted

    assert result.transition is None

    assert result.failure.stage == FailureStage.INGESTION

    assert result.failure.direction == Direction.INBOUND

    assert result.failure.reason_code == "ACTIVITY_NOT_CONFIGURED"

    assert AuditStore(connection).get(
        result.failure_audit_id
    ).details == result.failure

    requests = RequestStore(connection)

    assert requests.feedback.count() == 1
    assert requests.transitions.count() == 0

    repeated = ingress.ingest(event, NOW)

    assert repeated.failure_audit_id == result.failure_audit_id

    assert AuditStore(connection).count() == 1


def test_missing_state_retains_feedback(
    connection, ingress, domain_id,
):

    event = make_event(domain_id).model_copy(
        update={"patient_id": "MISSING-PATIENT"}
    )

    result = ingress.ingest(event, NOW)

    assert result.failure.reason_code == "STATE_UNAVAILABLE"

    assert result.transition is None

    assert RequestStore(connection).feedback.count() == 1

    assert RequestStore(connection).transitions.count() == 0


def test_configuration_failure_retains_feedback(
    connection, domain_id,
):

    def unavailable(_domain_id):

        raise RuntimeError(
            "Injected provider failure"
        )

    service = FeedbackIngestionService(
        connection,
        unavailable,
    )

    result = service.ingest(
        make_event(domain_id),
        NOW,
    )

    assert result.failure.reason_code == (
        "DOMAIN_CONFIGURATION_UNAVAILABLE"
    )

    assert result.transition is None

    assert RequestStore(connection).feedback.count() == 1

    assert AuditStore(connection).count() == 1


def test_replay_does_not_rebind_state_or_configuration(
    connection, ingress, domain_id, monkeypatch,
):

    event = make_event(domain_id)

    first = ingress.ingest(event, NOW)

    def forbidden(*args):

        raise AssertionError(
            "Historical proposal must not be reconstructed"
        )

    monkeypatch.setattr(
        DigitalTwinStateStore,
        "get_current",
        forbidden,
    )

    ingress.configuration_provider = forbidden

    repeated = ingress.ingest(
        event,
        NOW + timedelta(seconds=1),
    )

    assert repeated.transition == first.transition

    assert not repeated.transition_inserted


def test_incomplete_restricted_claims_remain_unresolved(
    ingress, domain_id,
):

    event = make_event(
        domain_id,
        "OBSERVATION_REPORTED",
    )

    result = ingress.ingest(event, NOW)

    assert result.transition is not None

    assert result.transition.operations[
        0
    ].claims == EvidenceClaims()

    assert result.failure is None


def test_temporal_anomaly_is_preserved_for_governance(
    ingress, domain_id,
):

    event = make_event(domain_id).model_copy(
        update={
            "occurred_at": NOW + timedelta(minutes=1),
        }
    )

    result = ingress.ingest(event, NOW)

    assert result.transition is not None

    assert result.event.occurred_at > result.event.received_at

    op = result.transition.operations[-1]

    assert op.value.recorded_at == event.occurred_at


def test_same_event_id_from_different_sources_is_distinct(
    connection, ingress, domain_id,
):

    event = make_event(domain_id)

    other = event.model_copy(
        update={"source_id": "DIFFERENT-SOURCE"}
    )

    first = ingress.ingest(event, NOW)

    second = ingress.ingest(other, NOW)

    assert first.transition.transition_id != (
        second.transition.transition_id
    )

    assert RequestStore(connection).feedback.count() == 2

    assert RequestStore(connection).transitions.count() == 2


def test_domain_mismatch_rejected(domain_id):

    other = (
        "UC02" if domain_id == "UC01" else "UC01"
    )

    with pytest.raises(
        FeedbackClassificationError,
        match="DOMAIN_CONFIGURATION_MISMATCH",
    ):

        classify_feedback(
            make_event(domain_id),
            configuration_provider(other),
            expected_state_version=1,
            requested_at=NOW,
        )


def test_caller_owned_transaction_rejected(
    connection, ingress, domain_id,
):

    with write_transaction(connection):

        with pytest.raises(
            RuntimeError,
            match="transaction ownership",
        ):

            ingress.ingest(
                make_event(domain_id),
                NOW,
            )

    assert RequestStore(connection).feedback.count() == 0
