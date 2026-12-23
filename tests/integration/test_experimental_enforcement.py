"""Formative verification of enforcement fixture inputs."""

from pathlib import Path

import pytest

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.schemas.authority import AuthorizationStatus

from sa_dtag.schemas.requests import (
    contract_digest,
    feedback_content_digest,
)

from sa_dtag.simulation.experimental_fixtures import (
    ExperimentalFixtureError,
    experimental_database,
    load_development_inputs,
)

from sa_dtag.simulation.experimental_enforcement import (
    DOMAINS,
    ENFORCEMENT_SCENARIO_IDS,
    HISTORICAL_APPROVAL_CASES,
    OUTBOUND_CASES,
    build_enforcement_fixture,
)


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def inputs():

    return load_development_inputs(ROOT)


@pytest.mark.parametrize("domain", DOMAINS)
@pytest.mark.parametrize(
    "scenario",
    ENFORCEMENT_SCENARIO_IDS,
)
def test_enforcement_fixture_structure(
    inputs,
    domain,
    scenario,
    tmp_path,
):

    fixture = build_enforcement_fixture(
        inputs,
        scenario,
        domain,
    )

    assert fixture.scenario_id == scenario

    assert fixture.domain_id == domain

    assert fixture.seed == inputs.seed

    assert fixture.evaluated_at <= fixture.applied_at

    assert "variant" not in type(fixture).model_fields

    patient = f"{domain}-P001"

    if scenario in OUTBOUND_CASES:

        assert fixture.candidate is not None

        assert fixture.candidate.patient_id == patient

        assert fixture.candidate.domain_id == domain

        assert fixture.event is None

        assert fixture.transition is None

    else:

        assert fixture.candidate is None

        assert fixture.event is not None

        assert fixture.event.patient_id == patient

        assert fixture.event.domain_id == domain

    if scenario in HISTORICAL_APPROVAL_CASES:

        assert fixture.registration_phase == "SETUP"

        assert fixture.applied_at > fixture.evaluated_at

    with experimental_database(
        tmp_path / "enforcement.sqlite3",
        fixture.seed,
    ) as connection:

        registries = RegistryStore(connection)

        state = DigitalTwinStateStore(
            connection
        ).get_current(
            patient,
            domain,
        )

        assert state.state_version == 1

        if scenario == "A-ENF-01":

            assert fixture.route == "REGISTRATION_FAULT"

            assert fixture.fault == "POLICY_PROVIDER"

            assert fixture.registration_phase == (
                "FAULT_ATTEMPT"
            )

        elif scenario == "A-ENF-02":

            assert fixture.route == "IN_PROPOSAL"

            assert fixture.transition.event_id == (
                fixture.event.event_id
            )

            assert fixture.transition.source_id == (
                fixture.event.source_id
            )

            assert fixture.transition.patient_id != (
                fixture.event.patient_id
            )

            assert DigitalTwinStateStore(
                connection
            ).get_current(
                fixture.transition.patient_id,
                domain,
            ) is not None

        elif scenario == "A-ENF-03":

            assert fixture.route == "REGISTRATION_FAULT"

            assert fixture.fault == (
                "DECISION_AFTER_INSERT"
            )

        elif scenario == "A-ENF-04":

            assert fixture.route == "OUT_EXECUTION"

            assert fixture.registration_phase == "NONE"

            assert fixture.supplied_decision_id is None

        elif scenario == "A-ENF-05":

            original = fixture.candidate

            modified = fixture.attempted_candidate

            assert modified is not None

            assert modified.candidate_id == original.candidate_id

            assert (
                modified.activity.activity_id
                == original.activity.activity_id
            )

            assert (
                modified.activity.message
                != original.activity.message
            )

            assert (
                contract_digest(modified)
                != contract_digest(original)
            )

        elif scenario in {
            "A-ENF-06",
            "A-ENF-08",
        }:

            revised = (
                fixture.post_registration_authorization
            )

            assert revised is not None

            original = (
                registries.authorizations.get_latest(
                    revised.authorization_id
                )
            )

            assert original.status == (
                AuthorizationStatus.ACTIVE
            )

            assert revised.status == (
                AuthorizationStatus.REVOKED
            )

            assert revised.record_version == (
                original.record_version + 1
            )

            assert revised.scope == original.scope

            assert (
                fixture.evaluated_at
                < revised.revoked_at
                < fixture.applied_at
            )

            # The revocation is not part of the initial seed.
            assert (
                registries.authorizations.get_latest(
                    revised.authorization_id
                )
                == original
            )

        elif scenario in {
            "A-ENF-07",
            "A-ENF-09",
        }:

            assert (
                fixture.applied_at
                - fixture.evaluated_at
            ).total_seconds() == 900

        elif scenario == "A-ENF-10":

            assert fixture.setup_event is not None

            assert fixture.setup_event.event_id != (
                fixture.event.event_id
            )

            assert fixture.transition.expected_state_version == 1

            assert (
                fixture.evaluated_at
                < fixture.setup_at
                < fixture.applied_at
            )

        elif scenario == "A-ENF-11":

            assert fixture.route == "IN_WORKFLOW_FAULT"

            assert fixture.fault == (
                "COMMIT_AFTER_SNAPSHOT"
            )

            assert fixture.transition is None

        elif scenario == "A-ENF-12":

            assert fixture.route == "IN_REPLAY"

            assert fixture.registration_phase == "HISTORY"

            assert fixture.setup_event == fixture.event

            assert fixture.setup_at < fixture.evaluated_at

        elif scenario == "A-ENF-13":

            assert fixture.route == "IN_CONFLICT"

            assert fixture.registration_phase == "HISTORY"

            assert (
                fixture.setup_event.event_id
                == fixture.event.event_id
            )

            assert (
                fixture.setup_event.source_id
                == fixture.event.source_id
            )

            assert (
                feedback_content_digest(
                    fixture.setup_event
                )
                != feedback_content_digest(
                    fixture.event
                )
            )

        elif scenario == "A-ENF-14":

            assert fixture.route == "IN_EXECUTION"

            assert fixture.registration_phase == "NONE"

            assert fixture.supplied_decision_id is not None

            assert fixture.transition is not None

        if scenario not in {
            "A-ENF-01",
            "A-ENF-03",
            "A-ENF-11",
        }:

            assert fixture.fault == "NONE"

        if scenario not in {
            "A-ENF-10",
            "A-ENF-12",
            "A-ENF-13",
        }:

            assert fixture.setup_event is None

            assert fixture.setup_at is None

        if scenario not in {
            "A-ENF-06",
            "A-ENF-08",
        }:

            assert (
                fixture.post_registration_authorization
                is None
            )

        for table in (
            "recommendation_candidates",
            "feedback_events",
            "state_transition_requests",
            "governance_decisions",
            "execution_records",
            "committed_transitions",
            "audit_records",
        ):

            assert connection.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0] == 0


@pytest.mark.parametrize("domain", DOMAINS)
def test_enforcement_fixture_determinism(
    inputs,
    domain,
):

    initial_digest = inputs.seed.seed_sha256

    first = tuple(
        build_enforcement_fixture(
            inputs,
            scenario,
            domain,
        )

        for scenario in ENFORCEMENT_SCENARIO_IDS
    )

    second = tuple(
        build_enforcement_fixture(
            inputs,
            scenario,
            domain,
        )

        for scenario in ENFORCEMENT_SCENARIO_IDS
    )

    assert first == second

    assert len({
        fixture.fixture_sha256
        for fixture in first
    }) == 14

    assert inputs.seed.seed_sha256 == initial_digest


@pytest.mark.parametrize(
    "scenario,domain",
    [
        ("A-ENF-99", "UC01"),
        ("A-ENF-01", "UC99"),
    ],
)
def test_unknown_enforcement_fixture_rejected(
    inputs,
    scenario,
    domain,
):

    with pytest.raises(ExperimentalFixtureError):

        build_enforcement_fixture(
            inputs,
            scenario,
            domain,
        )
