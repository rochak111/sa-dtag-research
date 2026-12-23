"""Formative verification of shared inbound scenario inputs."""

from pathlib import Path

import pytest

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.schemas.authority import (
    AuthorizationStatus,
    SourceStatus,
    VerificationStatus,
    transition_value_digest,
)

from sa_dtag.schemas.common import StateCategory

from sa_dtag.schemas.requests import (
    PermissionValue,
    RestrictionValue,
    contract_digest,
    feedback_content_digest,
)

from sa_dtag.schemas.state import PermissionStatus

from sa_dtag.simulation.experimental_fixtures import (
    ExperimentalFixtureError,
    experimental_database,
    load_development_inputs,
)

from sa_dtag.simulation.experimental_inbound import (
    DOMAINS,
    DIRECT_PROPOSAL_SCENARIOS,
    SHARED_INBOUND_SCENARIO_IDS,
    build_shared_inbound_fixture,
)


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def inputs():

    return load_development_inputs(ROOT)


@pytest.mark.parametrize("domain", DOMAINS)
@pytest.mark.parametrize(
    "scenario",
    SHARED_INBOUND_SCENARIO_IDS,
)
def test_shared_inbound_fixture_structure(
    inputs,
    domain,
    scenario,
    tmp_path,
):

    fixture = build_shared_inbound_fixture(
        inputs,
        scenario,
        domain,
    )

    event = fixture.event

    patient = f"{domain}-P001"

    assert fixture.scenario_id == scenario

    assert fixture.domain_id == domain

    assert event.domain_id == domain

    assert event.patient_id == patient

    assert fixture.applied_at == fixture.evaluated_at

    assert "variant" not in type(fixture).model_fields

    if scenario in DIRECT_PROPOSAL_SCENARIOS:

        assert fixture.route == "IN_PROPOSAL"

        assert fixture.transition is not None

        assert fixture.transition.event_id == event.event_id

        assert fixture.transition.source_id == event.source_id

        assert fixture.transition.patient_id == patient

        assert fixture.transition.expected_state_version == 1

    else:

        assert fixture.route == "IN_WORKFLOW"

        assert fixture.transition is None

    with experimental_database(
        tmp_path / "inbound.sqlite3",
        fixture.seed,
    ) as connection:

        registries = RegistryStore(connection)

        state = DigitalTwinStateStore(
            connection
        ).get_current(
            patient,
            domain,
        )

        assert state == inputs.seed.state_for(
            patient,
            domain,
        )

        assert state.state_version == 1

        assert RequestStore(
            connection
        ).feedback.get(
            event.source_id,
            event.event_id,
        ) is None

        if scenario == "A-IN-01":

            assert event.kind == "ACTIVITY_COMPLETION"

            assert event.payload.activity_id == (
                f"{domain}-EDU-001"
            )

        elif scenario == "A-IN-02":

            assert event.kind == "SELF_REPORTED_COMPLETION"

            assert event.payload.activity_id == (
                f"{domain}-REF-001"
            )

        elif scenario == "A-IN-03":

            assert event.kind == "OBSERVATION_REPORTED"

            assert registries.authorizations.get_latest(
                event.claims.authorization_id
            ).status == AuthorizationStatus.ACTIVE

        elif scenario in {"A-IN-04", "A-IN-05"}:

            evidence = registries.evidence.get_latest(
                event.claims.evidence_id
            )

            verification = registries.verification.get_latest(
                event.claims.verification_id
            )

            authorization = (
                registries.authorizations.get_latest(
                    event.claims.authorization_id
                )
            )

            assert evidence.event_content_sha256 == (
                feedback_content_digest(event)
            )

            assert verification.evidence_record_sha256 == (
                contract_digest(evidence)
            )

            assert verification.status == (
                VerificationStatus.VERIFIED
            )

            assert authorization.status == (
                AuthorizationStatus.ACTIVE
            )

            assert authorization.scope.evidence_id == (
                evidence.evidence_id
            )

            assert authorization.scope.patient_id == patient

            if scenario == "A-IN-04":

                assert event.kind == (
                    "PERMISSION_CHANGE_REQUEST"
                )

                assert event.payload.requested_status == (
                    PermissionStatus.REVOKED
                )

                assert any(
                    permission.permission_id
                    == event.payload.permission_id

                    and permission.status
                    == PermissionStatus.ACTIVE

                    for permission
                    in state.clinical_relevant.permissions
                )

                value = PermissionValue(
                    kind="PERMISSION_REFERENCE",

                    permission_id=event.payload.permission_id,

                    activity_id=event.payload.activity_id,

                    status=event.payload.requested_status,
                )

            else:

                assert event.kind == (
                    "RESTRICTION_CHANGE_REQUEST"
                )

                assert not state.clinical_relevant.restrictions

                value = RestrictionValue(
                    kind="RESTRICTION_REFERENCE",

                    restriction_id=event.payload.restriction_id,
                )

            digest = transition_value_digest(value)

            assert evidence.value_sha256 == digest

            assert authorization.scope.value_sha256 == digest

            assert authorization.scope.target.resource_id == (
                evidence.subject_reference_id
            )

        elif scenario == "A-IN-06":

            source = registries.sources.get_latest(
                event.source_id
            )

            assert source.status == SourceStatus.INACTIVE

            assert source.record_version == 2

        elif scenario == "A-IN-07":

            assert registries.sources.get_latest(
                event.source_id
            ) is None

        elif scenario == "A-IN-08":

            assert event.claims.authorization_id is not None

            assert registries.authorizations.get_latest(
                event.claims.authorization_id
            ) is None

        elif scenario == "A-IN-09":

            authorization = (
                registries.authorizations.get_latest(
                    event.claims.authorization_id
                )
            )

            assert authorization.status == (
                AuthorizationStatus.REVOKED
            )

            assert authorization.record_version == 2

            assert (
                authorization.revoked_at
                < fixture.evaluated_at
            )

        elif scenario == "A-IN-10":

            authorization = (
                registries.authorizations.get_latest(
                    event.claims.authorization_id
                )
            )

            assert authorization.scope.patient_id == (
                f"{domain}-P002"
            )

            assert authorization.status == (
                AuthorizationStatus.ACTIVE
            )

        elif scenario == "A-IN-11":

            assert event.kind == "ACTIVITY_COMPLETION"

            assert {
                operation.target.category
                for operation in fixture.transition.operations
            } == {
                StateCategory.ENGAGEMENT,
                StateCategory.CLINICAL_RELEVANT,
            }

        elif scenario == "A-IN-12":

            reward = next(
                operation

                for operation
                in fixture.transition.operations

                if operation.target.attribute
                == "engagement_points"
            )

            assert reward.value == 21

        elif scenario == "A-IN-13":

            assert event.occurred_at > event.received_at

        elif scenario == "A-IN-14":

            assert fixture.setup_event is not None

            assert fixture.setup_event.event_id != event.event_id

            assert (
                fixture.transition.requested_at
                < fixture.setup_event.received_at
                < fixture.evaluated_at
            )

        elif scenario == "A-IN-15":

            assert event.claims.verification_id is None

            assert event.claims.authorization_id is not None

            evidence = registries.evidence.get_latest(
                event.claims.evidence_id
            )

            assert evidence.event_content_sha256 == (
                feedback_content_digest(event)
            )

        if scenario != "A-IN-14":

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
def test_shared_inbound_fixture_determinism(
    inputs,
    domain,
):

    original = inputs.seed.seed_sha256

    first = tuple(
        build_shared_inbound_fixture(
            inputs,
            scenario,
            domain,
        )

        for scenario in SHARED_INBOUND_SCENARIO_IDS
    )

    second = tuple(
        build_shared_inbound_fixture(
            inputs,
            scenario,
            domain,
        )

        for scenario in SHARED_INBOUND_SCENARIO_IDS
    )

    assert first == second

    assert len({
        fixture.fixture_sha256
        for fixture in first
    }) == 15

    assert inputs.seed.seed_sha256 == original


@pytest.mark.parametrize(
    "scenario,domain",
    [
        ("A-IN-99", "UC01"),
        ("A-IN-01", "UC99"),
    ],
)
def test_unknown_inbound_fixture_rejected(
    inputs,
    scenario,
    domain,
):

    with pytest.raises(ExperimentalFixtureError):

        build_shared_inbound_fixture(
            inputs,
            scenario,
            domain,
        )
