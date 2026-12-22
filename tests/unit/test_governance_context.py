from __future__ import annotations

import json

from datetime import datetime, timezone
from pathlib import Path

import pytest

from pydantic import ValidationError

from sa_dtag.governance.context import (
    GovernanceContextError,
    governance_evaluation_scope,
)

from sa_dtag.governance.registry_resolution import (
    RegistryResolutionError,
)

from sa_dtag.governance.policy_loader import (
    load_policy_set,
)

from sa_dtag.persistence.database import (
    connect_database,
    write_transaction,
)

from sa_dtag.persistence.migrations import (
    initialize_schema,
)

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.persistence.state_store import (
    DigitalTwinStateStore,
)

from sa_dtag.schemas.common import Direction

from sa_dtag.schemas.authority import OperationAction

from sa_dtag.schemas.governance import ExperimentalVariant

from sa_dtag.schemas.requests import (
    RecommendationCandidate,
    FeedbackEvent,
    StateTransition,
    contract_digest,
)

from sa_dtag.schemas.state import DigitalTwinState

from sa_dtag.simulation.configuration import (
    load_domain_configuration,
)


ROOT = Path(__file__).resolve().parents[2]

DATASET = (
    ROOT
    / "datasets"
    / "synthetic"
    / "generated"
    / "v1"
)

NOW = datetime(
    2026,
    1,
    1,
    12,
    0,
    0,
    tzinfo=timezone.utc,
)


def read_records(filename, model):

    records = json.loads(
        (DATASET / filename).read_text(
            encoding="utf-8"
        )
    )

    return [
        model.model_validate(record)
        for record in records
    ]


def load_configuration(domain_id):

    return load_domain_configuration(
        ROOT / "configs" / "domains"
        / f"{domain_id.lower()}.yaml",

        ROOT / "configs" / "domains"
        / "shared_feedback_v1.yaml",
    )


@pytest.fixture
def connection(tmp_path):

    conn = connect_database(
        tmp_path / "governance_context.sqlite3"
    )

    initialize_schema(conn)

    try:
        yield conn

    finally:
        conn.close()


@pytest.fixture
def records(connection):

    state = next(
        state

        for state in read_records(
            "initial_states.json",
            DigitalTwinState,
        )

        if state.profile.patient_id == "UC01-P001"
    )

    candidate = next(
        candidate

        for candidate in read_records(
            "recommendations.json",
            RecommendationCandidate,
        )

        if candidate.patient_id == "UC01-P001"
    )

    transition = next(
        transition

        for transition in read_records(
            "state_transitions.json",
            StateTransition,
        )

        if transition.patient_id == "UC01-P001"
    )

    event = next(
        event

        for event in read_records(
            "feedback_events.json",
            FeedbackEvent,
        )

        if (
            event.event_id == transition.event_id

            and event.source_id == transition.source_id
        )
    )

    states = DigitalTwinStateStore(connection)

    states.initialize(state)

    requests = RequestStore(connection)

    requests.candidates.append(candidate)

    return {
        "state": state,
        "candidate": candidate,
        "transition": transition,
        "event": event,
    }


@pytest.fixture
def policy_set():

    return load_policy_set(
        ROOT,
        ExperimentalVariant.B1,
    )


@pytest.fixture
def configuration():

    return load_configuration("UC01")


def persist_inbound(
    connection,
    records,
    event=None,
):

    requests = RequestStore(connection)

    if event is None:

        event = records["event"]

    requests.feedback.append(event)

    requests.transitions.append(
        records["transition"]
    )


def test_outbound_context(
    connection,
    records,
    policy_set,
    configuration,
):

    candidate = records["candidate"]

    with write_transaction(connection):

        with governance_evaluation_scope(
            connection,
            candidate,
            policy_set,
            configuration,
            NOW,
        ) as context:

            assert context.direction == Direction.OUTBOUND

            assert context.variant == ExperimentalVariant.B1

            assert context.request == candidate

            assert context.state == records["state"]

            assert context.event is None

            assert context.idempotency is None

            assert context.request_id == candidate.candidate_id

            assert context.patient_id == candidate.patient_id

            assert context.domain_id == candidate.domain_id

            assert context.source_id == candidate.source_id

            assert (
                context.expected_state_version
                == candidate.expected_state_version
            )

            assert context.evaluated_at == NOW

            assert context.operation_actions == (
                OperationAction.DELIVER_ACTIVITY,
            )

            assert (
                context.request_binding_fields()["request_sha256"]
                == contract_digest(candidate)
            )


def test_inbound_context(
    connection,
    records,
    policy_set,
    configuration,
):

    persist_inbound(connection, records)

    transition = records["transition"]

    with write_transaction(connection):

        with governance_evaluation_scope(
            connection,
            transition,
            policy_set,
            configuration,
            NOW,
        ) as context:

            assert context.direction == Direction.INBOUND

            assert context.request == transition

            assert context.state == records["state"]

            assert context.event == records["event"]

            assert context.idempotency is not None

            assert context.idempotency.status.value == "NEW"

            assert (
                context.request_id
                == transition.transition_id
            )

            assert len(context.operation_actions) >= 1

            fields = context.request_binding_fields()

            assert (
                fields["request_sha256"]
                == contract_digest(transition)
            )

            assert fields["event_id"] == records["event"].event_id


def test_registry_resolution_remains_lazy(
    connection,
    records,
    policy_set,
    configuration,
):

    with write_transaction(connection):

        with governance_evaluation_scope(
            connection,
            records["candidate"],
            policy_set,
            configuration,
            NOW,
        ) as context:

            assert context.registries.bindings() == ()


def test_unpersisted_request_rejected(
    connection,
    records,
    policy_set,
    configuration,
):

    candidate = records["candidate"].model_copy(
        update={
            "candidate_id": "UNPERSISTED-CANDIDATE-001",
        }
    )

    with write_transaction(connection):

        with pytest.raises(
            GovernanceContextError,
            match="has not been persisted",
        ):

            with governance_evaluation_scope(
                connection,
                candidate,
                policy_set,
                configuration,
                NOW,
            ):

                pytest.fail("Unexpected context creation.")


def test_request_digest_mismatch_rejected(
    connection,
    records,
    policy_set,
    configuration,
):

    candidate = records["candidate"].model_copy(
        update={
            "expected_state_version": 99,
        }
    )

    with write_transaction(connection):

        with pytest.raises(
            GovernanceContextError,
            match="differs from the persisted request",
        ):

            with governance_evaluation_scope(
                connection,
                candidate,
                policy_set,
                configuration,
                NOW,
            ):

                pytest.fail("Unexpected context creation.")


def test_missing_inbound_event_rejected(
    connection,
    records,
    policy_set,
    configuration,
):

    requests = RequestStore(connection)

    requests.transitions.append(
        records["transition"]
    )

    with write_transaction(connection):

        with pytest.raises(
            GovernanceContextError,
            match="no persisted feedback event",
        ):

            with governance_evaluation_scope(
                connection,
                records["transition"],
                policy_set,
                configuration,
                NOW,
            ):

                pytest.fail("Unexpected context creation.")


def test_event_context_mismatch_preserved(
    connection,
    records,
    policy_set,
    configuration,
):

    event = records["event"].model_copy(
        update={
            "patient_id": "MISMATCHED-PATIENT-001",
        }
    )

    persist_inbound(
        connection,
        records,
        event=event,
    )

    with write_transaction(connection):

        with governance_evaluation_scope(
            connection,
            records["transition"],
            policy_set,
            configuration,
            NOW,
        ) as context:

            assert context.event is not None

            assert (
                context.event.patient_id
                != context.patient_id
            )


def test_missing_state_preserved(
    connection,
    records,
    policy_set,
    configuration,
):

    candidate = records["candidate"].model_copy(
        update={
            "candidate_id": "UNKNOWN-PATIENT-CANDIDATE",
            "patient_id": "UNKNOWN-PATIENT-001",
        }
    )

    RequestStore(connection).candidates.append(
        candidate
    )

    with write_transaction(connection):

        with governance_evaluation_scope(
            connection,
            candidate,
            policy_set,
            configuration,
            NOW,
        ) as context:

            assert context.state is None


def test_state_version_mismatch_preserved(
    connection,
    records,
    policy_set,
    configuration,
):

    candidate = records["candidate"].model_copy(
        update={
            "candidate_id": "VERSION-MISMATCH-CANDIDATE",
            "expected_state_version": 99,
        }
    )

    RequestStore(connection).candidates.append(
        candidate
    )

    with write_transaction(connection):

        with governance_evaluation_scope(
            connection,
            candidate,
            policy_set,
            configuration,
            NOW,
        ) as context:

            assert context.state is not None

            assert (
                context.state.state_version
                != context.expected_state_version
            )


def test_wrong_domain_configuration_rejected(
    connection,
    records,
    policy_set,
):

    wrong_configuration = load_configuration("UC02")

    with write_transaction(connection):

        with pytest.raises(
            GovernanceContextError,
            match="Domain configuration does not match",
        ):

            with governance_evaluation_scope(
                connection,
                records["candidate"],
                policy_set,
                wrong_configuration,
                NOW,
            ):

                pytest.fail("Unexpected context creation.")


def test_active_transaction_required(
    connection,
    records,
    policy_set,
    configuration,
):

    with pytest.raises(
        GovernanceContextError,
        match="active transaction",
    ):

        with governance_evaluation_scope(
            connection,
            records["candidate"],
            policy_set,
            configuration,
            NOW,
        ):

            pytest.fail("Unexpected context creation.")


def test_naive_evaluation_timestamp_rejected(
    connection,
    records,
    policy_set,
    configuration,
):

    naive_time = NOW.replace(tzinfo=None)

    with write_transaction(connection):

        with pytest.raises(ValidationError):

            with governance_evaluation_scope(
                connection,
                records["candidate"],
                policy_set,
                configuration,
                naive_time,
            ):

                pytest.fail("Unexpected context creation.")


def test_comparable_variant_contexts(
    connection,
    records,
    configuration,
):

    snapshots = []

    for variant in ExperimentalVariant:

        policies = load_policy_set(
            ROOT,
            variant,
        )

        with write_transaction(connection):

            with governance_evaluation_scope(
                connection,
                records["candidate"],
                policies,
                configuration,
                NOW,
            ) as context:

                assert context.variant == variant

                assert context.registries.bindings() == ()

                snapshots.append(
                    (
                        context.request,
                        context.state,
                        context.event,
                        context.configuration,
                        context.evaluated_at,
                        context.request_binding_fields(),
                    )
                )

    assert snapshots[0] == snapshots[1]


def test_context_does_not_execute(
    connection,
    records,
    policy_set,
    configuration,
):

    persist_inbound(connection, records)

    states = DigitalTwinStateStore(connection)

    before = states.get_current(
        records["transition"].patient_id,
        records["transition"].domain_id,
    )

    with write_transaction(connection):

        with governance_evaluation_scope(
            connection,
            records["transition"],
            policy_set,
            configuration,
            NOW,
        ):

            pass

    after = states.get_current(
        records["transition"].patient_id,
        records["transition"].domain_id,
    )

    assert after == before

    for table in (
        "governance_decisions",
        "execution_records",
        "committed_transitions",
    ):

        count = connection.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]

        assert count == 0


def test_registry_scope_closes_with_context(
    connection,
    records,
    policy_set,
    configuration,
):

    with write_transaction(connection):

        with governance_evaluation_scope(
            connection,
            records["candidate"],
            policy_set,
            configuration,
            NOW,
        ) as context:

            resolver = context.registries

        with pytest.raises(RegistryResolutionError):

            resolver.bindings()
