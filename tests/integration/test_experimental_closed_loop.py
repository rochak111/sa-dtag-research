"""Formative verification of closed-loop experimental plans."""

from pathlib import Path

import pytest

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.schemas.authority import (
    AuthorizationStatus,
    VerificationStatus,
)

from sa_dtag.schemas.requests import (
    contract_digest,
    feedback_content_digest,
)

from sa_dtag.schemas.state import PermissionStatus

from sa_dtag.simulation.experimental_fixtures import (
    ExperimentalFixtureError,
    experimental_database,
    load_development_inputs,
)

from sa_dtag.simulation.experimental_closed_loop import (
    CLOSED_LOOP_SCENARIO_IDS,
    DOMAINS,
    build_closed_loop_fixture,
)


ROOT = Path(__file__).resolve().parents[2]


STEP_COUNTS = {
    "B-LOOP-01": 4,
    "B-LOOP-02": 4,
    "B-LOOP-03": 3,
    "B-LOOP-04": 2,
    "B-LOOP-05": 2,
    "B-LOOP-06": 3,
    "B-LOOP-07": 1,
}


@pytest.fixture(scope="module")
def inputs():

    return load_development_inputs(ROOT)


@pytest.mark.parametrize("domain", DOMAINS)
@pytest.mark.parametrize(
    "scenario",
    CLOSED_LOOP_SCENARIO_IDS,
)
def test_closed_loop_fixture_structure(
    inputs,
    domain,
    scenario,
    tmp_path,
):

    fixture = build_closed_loop_fixture(
        inputs,
        scenario,
        domain,
    )

    plan = fixture.plan

    patient = f"{domain}-P001"

    steps = plan.steps

    assert fixture.scenario_id == scenario

    assert fixture.domain_id == domain

    assert fixture.route == "CLOSED_LOOP"

    assert plan.patient_id == patient

    assert plan.domain_id == domain

    assert len(steps) == STEP_COUNTS[scenario]

    assert "variant" not in type(fixture).model_fields

    assert "variant" not in type(plan).model_fields

    assert len({
        step.step_id
        for step in steps
    }) == len(steps)

    assert tuple(
        step.at for step in steps
    ) == tuple(
        sorted(step.at for step in steps)
    )

    with experimental_database(
        tmp_path / "closed-loop.sqlite3",
        fixture.seed,
    ) as connection:

        states = DigitalTwinStateStore(connection)

        registries = RegistryStore(connection)

        state = states.get_current(
            patient,
            domain,
        )

        assert state.state_version == 1

        assert contract_digest(state) == (
            plan.initial_state_sha256
        )

        assert steps[0].at >= state.updated_at

        for step in steps:

            if step.kind == "INBOUND":

                assert step.event.patient_id == patient

                assert step.event.domain_id == domain

                assert step.event.received_at <= step.at

        if scenario in {
            "B-LOOP-01",
            "B-LOOP-02",
        }:

            assert tuple(
                step.kind for step in steps
            ) == (
                "OUTBOUND",
                "INBOUND",
                "INBOUND",
                "OUTBOUND",
            )

            assert steps[1].event.kind == (
                "ACTIVITY_COMPLETION"
            )

            assert steps[2].event.kind == (
                "OBSERVATION_REPORTED"
            )

            verification = (
                registries.verification.get_latest(
                    steps[2].event.claims.verification_id
                )
            )

            assert verification.status == (
                VerificationStatus.VERIFIED

                if scenario == "B-LOOP-01"

                else VerificationStatus.INVALID
            )

        elif scenario == "B-LOOP-03":

            assert tuple(
                step.kind for step in steps
            ) == (
                "INBOUND",
                "INBOUND",
                "OUTBOUND",
            )

            assert steps[0].event.kind == (
                "ACTIVITY_COMPLETION"
            )

            assert steps[1].event.kind == (
                "OBSERVATION_REPORTED"
            )

            age = (
                steps[1].at
                - steps[1].event.occurred_at
            ).total_seconds()

            assert age == 3600

        elif scenario == "B-LOOP-04":

            assert steps[0].event.kind == (
                "PERMISSION_CHANGE_REQUEST"
            )

            assert steps[0].event.payload.requested_status == (
                PermissionStatus.REVOKED
            )

            assert state.profile.preferred_activity_ids == (
                f"{domain}-REM-001",
            )

            assert any(
                permission.status == PermissionStatus.ACTIVE

                and permission.activity_id
                == f"{domain}-REM-001"

                for permission
                in state.clinical_relevant.permissions
            )

            assert steps[1].kind == "OUTBOUND"

            assert steps[1].authorization_references == {
                f"{domain}-REM-001":
                    f"{patient}-AUTH-OUT",
            }

            authorization = (
                registries.authorizations.get_latest(
                    f"{patient}-AUTH-OUT"
                )
            )

            assert authorization.status == (
                AuthorizationStatus.ACTIVE
            )

        elif scenario == "B-LOOP-05":

            assert steps[0].event.kind == (
                "RESTRICTION_CHANGE_REQUEST"
            )

            assert not state.clinical_relevant.restrictions

            assert steps[1].kind == "OUTBOUND"

        elif scenario == "B-LOOP-06":

            assert steps[0].event.kind == (
                "ACTIVITY_COMPLETION"
            )

            assert steps[0].event == steps[1].event

            assert feedback_content_digest(
                steps[0].event
            ) == feedback_content_digest(
                steps[1].event
            )

            assert steps[1].at > steps[0].at

            assert steps[2].kind == "OUTBOUND"

        elif scenario == "B-LOOP-07":

            assert not state.profile.participation_enabled

            assert steps[0].kind == "OUTBOUND"

        # Preparation must not execute any workflow.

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
def test_closed_loop_fixture_determinism(
    inputs,
    domain,
):

    original_digest = inputs.seed.seed_sha256

    first = tuple(
        build_closed_loop_fixture(
            inputs,
            scenario,
            domain,
        )

        for scenario in CLOSED_LOOP_SCENARIO_IDS
    )

    second = tuple(
        build_closed_loop_fixture(
            inputs,
            scenario,
            domain,
        )

        for scenario in CLOSED_LOOP_SCENARIO_IDS
    )

    assert first == second

    assert len({
        fixture.fixture_sha256
        for fixture in first
    }) == 7

    assert sum(
        len(fixture.plan.steps)
        for fixture in first
    ) == 19

    assert inputs.seed.seed_sha256 == original_digest


@pytest.mark.parametrize(
    "scenario,domain",
    [
        ("B-LOOP-99", "UC01"),
        ("B-LOOP-01", "UC99"),
    ],
)
def test_unknown_closed_loop_fixture_rejected(
    inputs,
    scenario,
    domain,
):

    with pytest.raises(ExperimentalFixtureError):

        build_closed_loop_fixture(
            inputs,
            scenario,
            domain,
        )
