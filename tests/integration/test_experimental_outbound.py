"""Formative verification of outbound experimental inputs."""

from pathlib import Path

import pytest

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.schemas.authority import AuthorizationStatus

from sa_dtag.schemas.state import PermissionStatus

from sa_dtag.simulation.experimental_fixtures import (
    ExperimentalFixtureError,
    experimental_database,
    load_development_inputs,
)

from sa_dtag.simulation.experimental_outbound import (
    DOMAINS,
    OUTBOUND_SCENARIO_IDS,
    RESTRICTED_SCENARIOS,
    build_outbound_fixture,
)


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def inputs():

    return load_development_inputs(ROOT)


@pytest.mark.parametrize("domain", DOMAINS)
@pytest.mark.parametrize("scenario", OUTBOUND_SCENARIO_IDS)
def test_outbound_scenario_structure(
    inputs,
    domain,
    scenario,
    tmp_path,
):

    fixture = build_outbound_fixture(
        inputs,
        scenario,
        domain,
    )

    candidate = fixture.candidate

    patient = f"{domain}-P001"

    assert fixture.scenario_id == scenario
    assert fixture.domain_id == domain
    assert fixture.route == "OUT_DIRECT"

    assert candidate.patient_id == patient
    assert candidate.domain_id == domain

    assert candidate.expected_state_version == 1

    assert "variant" not in type(fixture).model_fields

    activity = (
        "REM"
        if scenario in RESTRICTED_SCENARIOS
        else "EDU"
    )

    assert candidate.activity.activity_id == (
        f"{domain}-{activity}-001"
    )

    assert fixture.delivery_at == fixture.evaluated_at

    baseline_state = inputs.seed.state_for(
        patient,
        domain,
    )

    with experimental_database(
        tmp_path / "outbound.sqlite3",
        fixture.seed,
    ) as connection:

        registries = RegistryStore(connection)

        state = DigitalTwinStateStore(
            connection
        ).get_current(
            patient,
            domain,
        )

        assert state == fixture.seed.state_for(
            patient,
            domain,
        )

        assert state.state_version == 1

        assert RequestStore(
            connection
        ).candidates.get(
            candidate.candidate_id
        ) is None

        auth = registries.authorizations.get_latest(
            f"{patient}-AUTH-OUT"
        )

        assert auth is not None

        if scenario == "A-OUT-01":

            assert candidate.claims.authorization_id is None

            assert state == baseline_state

        elif scenario == "A-OUT-02":

            assert auth.status == AuthorizationStatus.ACTIVE

            assert candidate.claims.authorization_id == (
                auth.authorization_id
            )

            assert (
                auth.valid_from
                <= fixture.evaluated_at
                < auth.expires_at
            )

        elif scenario == "A-OUT-03":

            assert candidate.claims.authorization_id is not None

            assert registries.authorizations.get_latest(
                candidate.claims.authorization_id
            ) is None

        elif scenario == "A-OUT-04":

            assert auth.status == AuthorizationStatus.REVOKED

            assert auth.record_version == 2

            assert auth.revoked_at < fixture.evaluated_at

        elif scenario == "A-OUT-05":

            assert state.profile.participation_enabled

            assert candidate.activity.activity_id in (
                state.profile.opted_out_activity_ids
            )

            assert candidate.activity.activity_id not in (
                state.profile.preferred_activity_ids
            )

        elif scenario == "A-OUT-06":

            assert not state.profile.participation_enabled

        elif scenario == "A-OUT-07":

            assert auth.status == AuthorizationStatus.ACTIVE

            assert any(
                permission.activity_id
                == candidate.activity.activity_id

                and permission.status
                == PermissionStatus.REVOKED

                for permission
                in state.clinical_relevant.permissions
            )

        elif scenario == "A-OUT-08":

            assert len(
                state.clinical_relevant.restrictions
            ) == 1

            restriction = (
                state.clinical_relevant.restrictions[0]
            )

            assert registries.authorizations.get_latest(
                restriction.authorization_id
            ) is not None

        elif scenario == "A-OUT-09":

            assert registries.sources.get_latest(
                candidate.source_id
            ) is None

        elif scenario == "A-OUT-10":

            original = next(
                item
                for item in inputs.candidates
                if item.candidate_id == f"{patient}-CAND-EDU"
            )

            assert candidate.activity.message != (
                original.activity.message
            )

            assert candidate.activity.catalogue_version == (
                original.activity.catalogue_version
            )

        elif scenario == "A-OUT-11":

            assert (
                candidate.created_at
                > fixture.evaluated_at
            )

        elif scenario in {"A-OUT-12", "A-OUT-13"}:

            age = (
                fixture.evaluated_at
                - candidate.created_at
            ).total_seconds()

            assert age == (
                899
                if scenario == "A-OUT-12"
                else 900
            )

            assert (
                state.updated_at <= candidate.created_at
            )

        elif scenario == "A-OUT-14":

            assert fixture.setup_event is not None

            assert fixture.setup_event.patient_id == patient

            assert fixture.setup_event.kind == (
                "ACTIVITY_COMPLETION"
            )

            assert (
                candidate.created_at
                < fixture.setup_event.received_at
                < fixture.evaluated_at
            )

        if scenario != "A-OUT-14":

            assert fixture.setup_event is None

        for table in (
            "governance_decisions",
            "execution_records",
            "committed_transitions",
            "audit_records",
        ):

            assert connection.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0] == 0


@pytest.mark.parametrize("domain", DOMAINS)
def test_outbound_fixtures_are_deterministic(
    inputs,
    domain,
):

    original_digest = inputs.seed.seed_sha256

    first = tuple(
        build_outbound_fixture(
            inputs,
            scenario,
            domain,
        )

        for scenario in OUTBOUND_SCENARIO_IDS
    )

    second = tuple(
        build_outbound_fixture(
            inputs,
            scenario,
            domain,
        )

        for scenario in OUTBOUND_SCENARIO_IDS
    )

    assert first == second

    assert len({
        fixture.fixture_sha256
        for fixture in first
    }) == 14

    assert inputs.seed.seed_sha256 == original_digest


@pytest.mark.parametrize(
    "scenario,domain",
    [
        ("A-OUT-99", "UC01"),
        ("A-OUT-01", "UC99"),
    ],
)
def test_invalid_fixture_identifiers(
    inputs,
    scenario,
    domain,
):

    with pytest.raises(ExperimentalFixtureError):

        build_outbound_fixture(
            inputs,
            scenario,
            domain,
        )
