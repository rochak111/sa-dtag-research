"""Formative verification of enhanced experimental fixtures."""

from pathlib import Path

import pytest

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.schemas.authority import (
    AuthorizationStatus,
    EvidenceStatus,
    VerificationStatus,
    transition_value_digest,
)

from sa_dtag.schemas.common import Direction

from sa_dtag.schemas.requests import (
    ObservationValue,
    contract_digest,
    feedback_content_digest,
)

from sa_dtag.simulation.experimental_fixtures import (
    ExperimentalFixtureError,
    experimental_database,
    load_development_inputs,
)

from sa_dtag.simulation.experimental_enhanced import (
    DOMAINS,
    ENHANCED_INBOUND_SCENARIO_IDS,
    build_enhanced_inbound_fixture,
)


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def inputs():

    return load_development_inputs(ROOT)


@pytest.mark.parametrize("domain", DOMAINS)
@pytest.mark.parametrize(
    "scenario",
    ENHANCED_INBOUND_SCENARIO_IDS,
)
def test_enhanced_inbound_fixture_structure(
    inputs,
    domain,
    scenario,
    tmp_path,
):

    fixture = build_enhanced_inbound_fixture(
        inputs,
        scenario,
        domain,
    )

    event = fixture.event

    patient = f"{domain}-P001"

    assert fixture.scenario_id == scenario

    assert fixture.domain_id == domain

    assert fixture.route == "IN_WORKFLOW"

    assert fixture.transition is None

    assert fixture.setup_event is None

    assert event.patient_id == patient

    assert event.domain_id == domain

    assert fixture.evaluated_at == fixture.applied_at

    assert "variant" not in type(fixture).model_fields

    with experimental_database(
        tmp_path / "enhanced.sqlite3",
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

        authorization = (
            registries.authorizations.get_latest(
                event.claims.authorization_id
            )
        )

        # Shared basic authority remains valid in all
        # enhanced-specific experimental scenarios.

        assert authorization.status == (
            AuthorizationStatus.ACTIVE
        )

        assert authorization.scope.direction == (
            Direction.INBOUND
        )

        assert authorization.scope.patient_id == patient

        assert authorization.scope.domain_id == domain

        assert authorization.subject_source_id == (
            event.source_id
        )

        assert (
            authorization.valid_from
            <= fixture.evaluated_at
            < authorization.expires_at
        )

        if scenario == "A-ENH-13":

            assert event.kind == (
                "PERMISSION_CHANGE_REQUEST"
            )

            assert event.claims.evidence_id is None

            assert event.claims.verification_id is None

            assert event.claims.authorization_id is not None

        else:

            assert event.kind == "OBSERVATION_REPORTED"

            assert event.claims.evidence_id is not None

            assert event.claims.verification_id is not None

            evidence = registries.evidence.get_latest(
                event.claims.evidence_id
            )

            verification = (
                registries.verification.get_latest(
                    event.claims.verification_id
                )
            )

            value = ObservationValue(
                kind="OBSERVATION_REFERENCE",

                observation_id=event.payload.observation_id,

                observed_at=event.occurred_at,
            )

            value_digest = transition_value_digest(value)

            if scenario == "A-ENH-01":

                assert evidence is None

                assert verification is not None

            else:

                assert evidence is not None

                assert evidence.value_sha256 == value_digest

                if scenario == "A-ENH-02":

                    assert evidence.event_content_sha256 != (
                        feedback_content_digest(event)
                    )

                else:

                    assert evidence.event_content_sha256 == (
                        feedback_content_digest(event)
                    )

                if scenario == "A-ENH-07":

                    assert evidence.status == (
                        EvidenceStatus.CONFLICTED
                    )

                else:

                    assert evidence.status == (
                        EvidenceStatus.AVAILABLE
                    )

            if scenario == "A-ENH-03":

                assert verification is None

            else:

                assert verification is not None

                if evidence is not None:

                    assert (
                        verification.evidence_record_sha256
                        == contract_digest(evidence)
                    )

                if scenario == "A-ENH-04":

                    assert verification.status == (
                        VerificationStatus.UNVERIFIED
                    )

                elif scenario == "A-ENH-05":

                    assert verification.status == (
                        VerificationStatus.INVALID
                    )

                else:

                    assert verification.status == (
                        VerificationStatus.VERIFIED
                    )

                verifier = registries.sources.get_latest(
                    verification.verifier_source_id
                )

                context_matches = any(
                    context.patient_id == patient

                    and context.domain_id == domain

                    for context in verifier.contexts
                )

                assert context_matches == (
                    scenario != "A-ENH-06"
                )

            if scenario in {
                "A-ENH-08",
                "A-ENH-09",
            }:

                age_seconds = (
                    fixture.evaluated_at
                    - event.occurred_at
                ).total_seconds()

                assert age_seconds == (
                    3599

                    if scenario == "A-ENH-08"

                    else 3600
                )

                assert evidence.observed_at == (
                    event.occurred_at
                )

                assert (
                    evidence.observed_at
                    <= evidence.recorded_at
                    <= verification.assessed_at
                    <= fixture.evaluated_at
                )

            target_matches = (
                authorization.scope.target.resource_id
                == event.payload.observation_id
            )

            value_matches = (
                authorization.scope.value_sha256
                == value_digest
            )

            evidence_matches = (
                authorization.scope.evidence_id
                == event.claims.evidence_id
            )

            assert target_matches == (
                scenario != "A-ENH-10"
            )

            assert value_matches == (
                scenario != "A-ENH-11"
            )

            assert evidence_matches == (
                scenario != "A-ENH-12"
            )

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
def test_enhanced_fixture_determinism(
    inputs,
    domain,
):

    original_digest = inputs.seed.seed_sha256

    first = tuple(
        build_enhanced_inbound_fixture(
            inputs,
            scenario,
            domain,
        )

        for scenario in ENHANCED_INBOUND_SCENARIO_IDS
    )

    second = tuple(
        build_enhanced_inbound_fixture(
            inputs,
            scenario,
            domain,
        )

        for scenario in ENHANCED_INBOUND_SCENARIO_IDS
    )

    assert first == second

    assert len({
        fixture.fixture_sha256
        for fixture in first
    }) == 13

    assert (
        inputs.seed.seed_sha256
        == original_digest
    )


@pytest.mark.parametrize(
    "scenario,domain",
    [
        ("A-ENH-99", "UC01"),
        ("A-ENH-01", "UC99"),
    ],
)
def test_unknown_enhanced_fixture_rejected(
    inputs,
    scenario,
    domain,
):

    with pytest.raises(ExperimentalFixtureError):

        build_enhanced_inbound_fixture(
            inputs,
            scenario,
            domain,
        )
