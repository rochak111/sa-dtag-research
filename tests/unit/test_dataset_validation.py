import hashlib
import json
from pathlib import Path

import pytest

from sa_dtag.simulation.fixtures import (
    write_fixture_dataset,
)
from sa_dtag.simulation.validation import (
    DatasetValidationError,
    validate_fixture_dataset,
)


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def dataset(tmp_path):
    output = tmp_path / "dataset"
    write_fixture_dataset(ROOT, output)
    return output


def mutate_records(dataset, filename, mutation):
    path = dataset / filename

    records = json.loads(path.read_text())

    mutation(records)

    payload = json.dumps(
        records,
        indent=2,
        sort_keys=True,
    ).encode("utf-8")

    path.write_bytes(payload)

    # Intentionally update the manifest so that the semantic
    # validation is tested independently of checksum validation.
    manifest_path = dataset / "manifest.json"
    manifest = json.loads(manifest_path.read_text())

    manifest["files"][filename] = {
        "count": len(records),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }

    manifest_path.write_text(
        json.dumps(manifest, indent=2)
    )


def test_valid_dataset(dataset):
    manifest, bundle = validate_fixture_dataset(
        ROOT,
        dataset,
    )

    assert manifest["synthetic_only"] is True

    assert sum(
        len(records)
        for records in bundle.values()
    ) == 60


def test_modified_file_checksum_rejected(dataset):
    path = dataset / "sources.json"
    path.write_bytes(path.read_bytes() + b"\n")

    with pytest.raises(
        DatasetValidationError,
        match="Dataset checksum mismatch",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_incorrect_manifest_count_rejected(dataset):
    path = dataset / "manifest.json"
    manifest = json.loads(path.read_text())

    manifest["files"]["sources.json"]["count"] = 999
    path.write_text(json.dumps(manifest))

    with pytest.raises(
        DatasetValidationError,
        match="Record count mismatch",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_missing_dataset_file_rejected(dataset):
    (dataset / "sources.json").unlink()

    with pytest.raises(
        DatasetValidationError,
        match="Cannot read JSON file",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_configuration_checksum_mismatch(dataset):
    path = dataset / "manifest.json"
    manifest = json.loads(path.read_text())

    manifest["configuration_sha256"][
        "configs/domains/uc01.yaml"
    ] = "0" * 64

    path.write_text(json.dumps(manifest))

    with pytest.raises(
        DatasetValidationError,
        match="Configuration checksum mismatch",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_duplicate_json_key_rejected(dataset):
    path = dataset / "manifest.json"
    original = path.read_text()

    path.write_text(
        original.replace(
            "{",
            '{"dataset_id": "DUPLICATE",',
            1,
        )
    )

    with pytest.raises(
        DatasetValidationError,
        match="Duplicate JSON key",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_unexpected_record_field_rejected(dataset):
    mutate_records(
        dataset,
        "initial_states.json",
        lambda records: records[0].update(
            {"unexpected_field": True}
        ),
    )

    with pytest.raises(
        DatasetValidationError,
        match="Schema validation failed",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_duplicate_source_rejected(dataset):
    mutate_records(
        dataset,
        "sources.json",
        lambda records: records.append(records[0]),
    )

    with pytest.raises(
        DatasetValidationError,
        match="Duplicate source identifier",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_unknown_patient_rejected(dataset):
    mutate_records(
        dataset,
        "recommendations.json",
        lambda records: records[0].update(
            {"patient_id": "UNKNOWN-PATIENT"}
        ),
    )

    with pytest.raises(
        DatasetValidationError,
        match="Unknown patient",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_cross_domain_source_rejected(dataset):
    mutate_records(
        dataset,
        "recommendations.json",
        lambda records: records[0].update(
            {"source_id": "UC02-PERSONALIZER"}
        ),
    )

    with pytest.raises(
        DatasetValidationError,
        match="Source context mismatch",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_unknown_activity_rejected(dataset):
    mutate_records(
        dataset,
        "recommendations.json",
        lambda records: records[0]["activity"].update(
            {"activity_id": "UNKNOWN-ACTIVITY"}
        ),
    )

    with pytest.raises(
        DatasetValidationError,
        match="Unknown activity",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_evidence_event_digest_mismatch(dataset):
    mutate_records(
        dataset,
        "evidence.json",
        lambda records: records[0].update(
            {"event_content_sha256": "0" * 64}
        ),
    )

    with pytest.raises(
        DatasetValidationError,
        match="Evidence event digest mismatch",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_verification_evidence_digest_mismatch(dataset):
    mutate_records(
        dataset,
        "verification.json",
        lambda records: records[0].update(
            {"evidence_record_sha256": "0" * 64}
        ),
    )

    with pytest.raises(
        DatasetValidationError,
        match="Verification evidence digest mismatch",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_inbound_authorization_value_mismatch(dataset):
    def mutation(records):
        record = next(
            record
            for record in records
            if record["scope"]["direction"] == "INBOUND"
        )

        record["scope"]["value_sha256"] = "0" * 64

    mutate_records(
        dataset,
        "authorizations.json",
        mutation,
    )

    with pytest.raises(
        DatasetValidationError,
        match="Inbound authorization value mismatch",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_transition_state_version_mismatch(dataset):
    mutate_records(
        dataset,
        "state_transitions.json",
        lambda records: records[0].update(
            {"expected_state_version": 2}
        ),
    )

    with pytest.raises(
        DatasetValidationError,
        match="Transition state version mismatch",
    ):
        validate_fixture_dataset(ROOT, dataset)


def test_incorrect_engagement_reward_rejected(dataset):
    def mutation(records):
        operation = next(
            operation
            for operation in records[0]["operations"]
            if operation["target"]["attribute"]
            == "engagement_points"
        )

        operation["value"] = 99999

    mutate_records(
        dataset,
        "state_transitions.json",
        mutation,
    )

    with pytest.raises(
        DatasetValidationError,
        match="Engagement reward mismatch",
    ):
        validate_fixture_dataset(ROOT, dataset)
