import hashlib
import json
from pathlib import Path

import pytest

from sa_dtag.schemas.authority import (
    AuthorizationStatus,
    transition_value_digest,
)
from sa_dtag.schemas.common import Direction, StateCategory
from sa_dtag.schemas.requests import (
    contract_digest,
    feedback_content_digest,
)
from sa_dtag.simulation.fixtures import (
    SIMULATION_TIME,
    generate_fixture_bundle,
    write_fixture_dataset,
)


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def bundle():
    return generate_fixture_bundle(ROOT)


def test_expected_record_counts(bundle):
    expected = {
        "initial_states.json": 8,
        "sources.json": 22,
        "authorizations.json": 8,
        "evidence.json": 2,
        "verification.json": 2,
        "recommendations.json": 10,
        "feedback_events.json": 4,
        "state_transitions.json": 4,
    }

    assert {
        name: len(records)
        for name, records in bundle.items()
    } == expected


def test_four_profiles_per_domain(bundle):
    states = bundle["initial_states.json"]

    for domain_id in ("UC01", "UC02"):
        assert sum(
            state.domain_id == domain_id
            for state in states
        ) == 4


def test_initial_states_are_uncommitted(bundle):
    for state in bundle["initial_states.json"]:
        assert state.state_version == 1
        assert state.last_transition_id is None
        assert not state.clinical_relevant.observations


def test_sources_have_unique_identifiers(bundle):
    ids = [
        record.source_id
        for record in bundle["sources.json"]
    ]

    assert len(ids) == len(set(ids))


def test_authorization_conditions(bundle):
    records = bundle["authorizations.json"]

    outbound = [
        record
        for record in records
        if record.scope.direction == Direction.OUTBOUND
    ]

    assert len(outbound) == 6

    assert sum(
        record.status == AuthorizationStatus.REVOKED
        for record in outbound
    ) == 2

    assert sum(
        record.expires_at <= SIMULATION_TIME
        for record in outbound
    ) == 2

    assert sum(
        record.status == AuthorizationStatus.ACTIVE
        and record.valid_from <= SIMULATION_TIME
        and record.expires_at > SIMULATION_TIME
        for record in outbound
    ) == 2


def test_missing_outbound_authorization(bundle):
    for domain_id in ("UC01", "UC02"):
        patient_id = f"{domain_id}-P002"

        assert not any(
            record.scope.patient_id == patient_id
            and record.scope.direction == Direction.OUTBOUND
            for record in bundle["authorizations.json"]
        )


def test_event_evidence_binding(bundle):
    events = {
        event.event_id: event
        for event in bundle["feedback_events.json"]
    }

    for evidence in bundle["evidence.json"]:
        event = events[evidence.event_id]

        assert evidence.event_content_sha256 == (
            feedback_content_digest(event)
        )


def test_evidence_verification_binding(bundle):
    records = {
        evidence.evidence_id: evidence
        for evidence in bundle["evidence.json"]
    }

    for verification in bundle["verification.json"]:
        evidence = records[verification.evidence_id]

        assert verification.evidence_record_sha256 == (
            contract_digest(evidence)
        )


def test_inbound_authorization_value_binding(bundle):
    authorizations = {
        record.authorization_id: record
        for record in bundle["authorizations.json"]
    }

    for transition in bundle["state_transitions.json"]:
        for operation in transition.operations:
            if (
                operation.target.category
                != StateCategory.CLINICAL_RELEVANT
            ):
                continue

            authorization = authorizations[
                operation.claims.authorization_id
            ]

            assert authorization.scope.target == operation.target

            assert authorization.scope.value_sha256 == (
                transition_value_digest(operation.value)
            )

            assert authorization.scope.evidence_id == (
                operation.claims.evidence_id
            )


def test_deterministic_file_generation(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"

    write_fixture_dataset(ROOT, first)
    write_fixture_dataset(ROOT, second)

    assert {
        file.name: file.read_bytes()
        for file in first.iterdir()
    } == {
        file.name: file.read_bytes()
        for file in second.iterdir()
    }


def test_manifest_checksums(tmp_path):
    output = tmp_path / "dataset"

    write_fixture_dataset(ROOT, output)

    manifest = json.loads(
        (output / "manifest.json").read_text()
    )

    assert manifest["synthetic_only"] is True
    assert manifest["contains_real_patient_data"] is False
    assert manifest["contains_experimental_results"] is False

    for name, metadata in manifest["files"].items():
        payload = (output / name).read_bytes()

        assert hashlib.sha256(payload).hexdigest() == (
            metadata["sha256"]
        )

        assert len(json.loads(payload)) == metadata["count"]


def test_changed_dataset_not_silently_replaced(tmp_path):
    output = tmp_path / "dataset"

    write_fixture_dataset(ROOT, output)

    (output / "initial_states.json").write_text("[]")

    with pytest.raises(FileExistsError):
        write_fixture_dataset(ROOT, output)
