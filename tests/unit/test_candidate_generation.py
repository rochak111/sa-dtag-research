"""Formative verification of gamification candidate generation."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sa_dtag.gamification.candidate_generation import (
    CandidateGenerationError,
    CandidateGenerationService,
    build_candidate,
)

from sa_dtag.personalization.knowledge_based import (
    PersonalizationContext,
)

from sa_dtag.simulation.configuration import (
    load_domain_configuration,
)


ROOT = Path(__file__).resolve().parents[2]

SIMULATION_TIME = datetime(
    2026, 1, 1, 12, 0,
    tzinfo=timezone.utc,
)


@pytest.fixture(params=["UC01", "UC02"])
def domain_id(request):
    return request.param


@pytest.fixture
def configuration(domain_id):

    return load_domain_configuration(
        ROOT / "configs/domains" /
        f"{domain_id.lower()}.yaml",
        ROOT / "configs/domains/shared_feedback_v1.yaml",
    )


@pytest.fixture
def context(domain_id):

    return PersonalizationContext(
        patient_id=f"{domain_id}-P001",
        domain_id=domain_id,
        state_version=1,
        participation_enabled=True,
        preferred_activity_ids=(
            f"{domain_id}-EDU-001",
            f"{domain_id}-QUIZ-001",
        ),
    )


@pytest.fixture
def service():
    return CandidateGenerationService()


def replace_context(context, **changes):

    fields = context.model_dump(mode="python")
    fields.update(changes)

    return PersonalizationContext.model_validate(fields)


def generate(service, context, configuration, **changes):

    options = {
        "source_id": f"{context.domain_id}-PERSONALIZER",
        "created_at": SIMULATION_TIME,
    }

    options.update(changes)

    return service.generate(
        context,
        configuration,
        **options,
    )


def test_default_candidate(
    service, context, configuration, domain_id,
):

    candidate = generate(
        service, context, configuration,
    )

    assert candidate.patient_id == context.patient_id
    assert candidate.domain_id == domain_id

    assert candidate.source_id == (
        f"{domain_id}-PERSONALIZER"
    )

    assert candidate.expected_state_version == 1

    assert candidate.activity.activity_id == (
        f"{domain_id}-EDU-001"
    )

    assert candidate.activity.catalogue_version == (
        configuration.domain.catalogue_version
    )

    assert candidate.activity.message == (
        configuration.domain.activities[0].message
    )

    assert candidate.claims.authorization_id is None

    assert candidate.candidate_id.startswith("CAND-")


def test_deterministic_candidate_identity(
    service, context, configuration,
):

    first = generate(
        service, context, configuration,
    )

    second = generate(
        service, context, configuration,
    )

    assert first == second
    assert first.candidate_id == second.candidate_id


def test_candidate_identity_changes_with_time(
    service, context, configuration,
):

    first = generate(
        service, context, configuration,
    )

    second = generate(
        service, context, configuration,
        created_at=SIMULATION_TIME + timedelta(seconds=1),
    )

    assert first.candidate_id != second.candidate_id


def test_candidate_identity_changes_with_state_version(
    service, context, configuration,
):

    first = generate(
        service, context, configuration,
    )

    updated = replace_context(
        context,
        state_version=2,
    )

    second = generate(
        service, updated, configuration,
    )

    assert first.candidate_id != second.candidate_id

    assert second.expected_state_version == 2


def test_candidate_identity_changes_with_source(
    service, context, configuration, domain_id,
):

    first = generate(
        service, context, configuration,
    )

    second = generate(
        service, context, configuration,
        source_id=f"{domain_id}-ALTERNATE-SOURCE",
    )

    assert first.candidate_id != second.candidate_id


def test_restricted_factory_does_not_fabricate_authority(
    context, configuration, domain_id,
):

    candidate = build_candidate(
        context,
        configuration,
        activity_id=f"{domain_id}-REM-001",
        source_id=f"{domain_id}-PERSONALIZER",
        created_at=SIMULATION_TIME,
    )

    assert candidate.claims.authorization_id is None

    assert candidate.activity.activity_id == (
        f"{domain_id}-REM-001"
    )


def test_explicit_restricted_activity_reference(
    service, context, configuration, domain_id,
):

    reminder = f"{domain_id}-REM-001"
    authorization = f"{domain_id}-P001-AUTH-OUT"

    updated = replace_context(
        context,
        preferred_activity_ids=(reminder,),
    )

    candidate = generate(
        service,
        updated,
        configuration,
        authorization_references={
            reminder: authorization,
        },
    )

    assert candidate.activity.activity_id == reminder

    assert candidate.claims.authorization_id == (
        authorization
    )


def test_restricted_preference_without_reference(
    service, context, configuration, domain_id,
):

    reminder = f"{domain_id}-REM-001"

    updated = replace_context(
        context,
        preferred_activity_ids=(reminder,),
    )

    candidate = generate(
        service, updated, configuration,
    )

    assert candidate.activity.activity_id != reminder


def test_no_candidate_when_all_activities_opted_out(
    service, context, configuration,
):

    updated = replace_context(
        context,
        preferred_activity_ids=(),
        opted_out_activity_ids=tuple(
            activity.activity_id
            for activity in configuration.domain.activities
        ),
    )

    assert generate(
        service, updated, configuration,
    ) is None


def test_no_candidate_when_participation_disabled(
    service, context, configuration,
):

    updated = replace_context(
        context,
        participation_enabled=False,
    )

    assert generate(
        service, updated, configuration,
    ) is None


def test_domain_mismatch(
    service, context, configuration, domain_id,
):

    updated = replace_context(
        context,
        domain_id=(
            "UC02" if domain_id == "UC01" else "UC01"
        ),
    )

    with pytest.raises(CandidateGenerationError):

        generate(
            service, updated, configuration,
        )


def test_unknown_activity_rejected(
    context, configuration, domain_id,
):

    with pytest.raises(CandidateGenerationError):

        build_candidate(
            context,
            configuration,
            activity_id="UNKNOWN-ACTIVITY",
            source_id=f"{domain_id}-PERSONALIZER",
            created_at=SIMULATION_TIME,
        )


def test_unknown_authorization_activity_reference(
    service, context, configuration,
):

    with pytest.raises(CandidateGenerationError):

        generate(
            service,
            context,
            configuration,
            authorization_references={
                "UNKNOWN-ACTIVITY": "TEST-AUTH",
            },
        )


def test_unrestricted_authorization_reference_rejected(
    service, context, configuration, domain_id,
):

    with pytest.raises(CandidateGenerationError):

        generate(
            service,
            context,
            configuration,
            authorization_references={
                f"{domain_id}-EDU-001": "TEST-AUTH",
            },
        )


def test_catalogue_message_is_authoritative(
    context, configuration,
):

    original = configuration.domain.activities[0]

    class ModifiedMessageAdapter:

        def rank(self, context, configuration, **kwargs):

            return (
                original.model_copy(
                    update={
                        "message": "Unconfigured message",
                    },
                ),
            )

    service = CandidateGenerationService(
        ModifiedMessageAdapter()
    )

    candidate = generate(
        service, context, configuration,
    )

    assert candidate.activity.message == original.message


def test_candidate_adapts_after_participation(
    service, context, configuration, domain_id,
):

    first = generate(
        service, context, configuration,
    )

    updated = replace_context(
        context,
        state_version=2,
        previous_activity_ids=(
            f"{domain_id}-EDU-001",
        ),
    )

    before = updated.model_dump(mode="json")

    second = generate(
        service, updated, configuration,
    )

    assert first.activity.activity_id == (
        f"{domain_id}-EDU-001"
    )

    assert second.activity.activity_id == (
        f"{domain_id}-QUIZ-001"
    )

    assert second.expected_state_version == 2

    assert updated.model_dump(mode="json") == before
