"""Formative verification of isolated experimental fixtures."""

from pathlib import Path

import pytest

from pydantic import ValidationError

from sa_dtag.persistence.database import database_connection

from sa_dtag.persistence.registries import (
    RegistryStore,
    RegistryVersionError,
)

from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.schemas.authority import VerificationStatus

from sa_dtag.simulation.experimental_fixtures import (
    BASELINE_MANIFEST_SHA256,
    ExperimentalFixtureError,
    experimental_database,
    load_development_inputs,
    replace_initial_state,
    seed_experimental_database,
    validated_replace,
)


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def inputs():

    return load_development_inputs(ROOT)


def test_verified_baseline_inventory(inputs):

    seed = inputs.seed

    assert seed.baseline_manifest_sha256 == (
        BASELINE_MANIFEST_SHA256
    )

    assert len(seed.states) == 8
    assert len(seed.sources) == 22
    assert len(seed.authorizations) == 8
    assert len(seed.evidence) == 2
    assert len(seed.verification) == 2

    assert len(inputs.candidates) == 10
    assert len(inputs.events) == 4
    assert len(inputs.transitions) == 4


def test_seed_digest_is_deterministic(inputs):

    second = load_development_inputs(ROOT)

    assert inputs.seed == second.seed

    assert (
        inputs.seed.seed_sha256
        == second.seed.seed_sha256
    )


@pytest.mark.parametrize(
    "domain",
    ["UC01", "UC02"],
)
def test_initial_state_lookup(inputs, domain):

    state = inputs.seed.state_for(
        f"{domain}-P001",
        domain,
    )

    assert state.domain_id == domain

    assert state.state_version == 1


def test_unknown_initial_state_rejected(inputs):

    with pytest.raises(ExperimentalFixtureError):

        inputs.seed.state_for(
            "UNKNOWN-PATIENT",
            "UC01",
        )


def test_fixture_state_replacement_isolated(inputs):

    original = inputs.seed

    state = original.state_for(
        "UC01-P001", "UC01"
    )

    profile = validated_replace(
        state.profile,
        participation_enabled=False,
    )

    revised_state = validated_replace(
        state,
        profile=profile,
    )

    revised_seed = replace_initial_state(
        original,
        revised_state,
    )

    assert revised_seed.state_for(
        "UC01-P001", "UC01"
    ).profile.participation_enabled is False

    assert state.profile.participation_enabled is True

    assert (
        revised_seed.seed_sha256
        != original.seed_sha256
    )

    assert len(revised_seed.states) == 8


def test_replacement_revalidates_contract(inputs):

    state = inputs.seed.states[0]

    with pytest.raises(ValidationError):

        validated_replace(
            state,
            state_version=0,
        )


def test_database_initialization(inputs, tmp_path):

    with experimental_database(
        tmp_path / "experiment.sqlite3",
        inputs.seed,
    ) as connection:

        registries = RegistryStore(connection)

        states = DigitalTwinStateStore(connection)

        assert states.count_current_states() == 8

        assert states.count_state_versions() == 8

        assert registries.sources.count_versions() == 22

        assert (
            registries.authorizations.count_versions()
            == 8
        )

        assert registries.evidence.count_versions() == 2

        assert (
            registries.verification.count_versions()
            == 2
        )


def test_initialization_does_not_execute_operations(
    inputs,
    tmp_path,
):

    with experimental_database(
        tmp_path / "empty-execution.sqlite3",
        inputs.seed,
    ) as connection:

        for table in (
            "recommendation_candidates",
            "feedback_events",
            "state_transition_requests",
            "governance_decisions",
            "execution_records",
            "committed_transitions",
            "audit_records",
        ):

            count = connection.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]

            assert count == 0


def test_equivalent_seeds_in_separate_databases(
    inputs,
    tmp_path,
):

    with experimental_database(
        tmp_path / "b1.sqlite3",
        inputs.seed,
    ) as b1:

        with experimental_database(
            tmp_path / "p1.sqlite3",
            inputs.seed,
        ) as p1:

            for state in inputs.seed.states:

                assert (
                    DigitalTwinStateStore(b1).get_current(
                        state.patient_id,
                        state.domain_id,
                    )
                    == DigitalTwinStateStore(p1).get_current(
                        state.patient_id,
                        state.domain_id,
                    )
                    == state
                )

            verification = inputs.seed.verification[0]

            revised = validated_replace(
                verification,
                record_version=2,
                status=VerificationStatus.INVALID,
            )

            RegistryStore(b1).verification.append(
                revised
            )

            assert (
                RegistryStore(p1).verification.get_latest(
                    verification.verification_id
                )
                == verification
            )


def test_controlled_registry_revision(inputs, tmp_path):

    verification = inputs.seed.verification[0]

    revised = validated_replace(
        verification,
        record_version=2,
        status=VerificationStatus.INVALID,
    )

    seed = validated_replace(
        inputs.seed,
        verification=(
            *inputs.seed.verification,
            revised,
        ),
    )

    with experimental_database(
        tmp_path / "revision.sqlite3",
        seed,
    ) as connection:

        history = RegistryStore(
            connection
        ).verification.history(
            verification.verification_id
        )

        assert history == (
            verification,
            revised,
        )


def test_existing_database_not_overwritten(
    inputs,
    tmp_path,
):

    path = tmp_path / "existing.sqlite3"

    original = b"DO NOT OVERWRITE"

    path.write_bytes(original)

    with pytest.raises(FileExistsError):

        with experimental_database(
            path,
            inputs.seed,
        ):
            pytest.fail("Existing path was accepted")

    assert path.read_bytes() == original


def test_reseeding_existing_database_rejected(
    inputs,
    tmp_path,
):

    with experimental_database(
        tmp_path / "reseed.sqlite3",
        inputs.seed,
    ) as connection:

        with pytest.raises(ExperimentalFixtureError):

            seed_experimental_database(
                connection,
                inputs.seed,
            )


def test_seed_failure_rolls_back_all_initial_records(
    inputs,
    tmp_path,
):

    source = inputs.seed.sources[0]

    version_gap = validated_replace(
        source,
        record_version=3,
    )

    seed = validated_replace(
        inputs.seed,
        sources=(
            *inputs.seed.sources,
            version_gap,
        ),
    )

    path = tmp_path / "failed-seed.sqlite3"

    with pytest.raises(RegistryVersionError):

        with experimental_database(
            path,
            seed,
        ):
            pytest.fail("Invalid seed was accepted")

    with database_connection(path) as connection:

        assert (
            RegistryStore(connection)
            .sources.count_versions()
            == 0
        )

        assert (
            DigitalTwinStateStore(connection)
            .count_state_versions()
            == 0
        )
