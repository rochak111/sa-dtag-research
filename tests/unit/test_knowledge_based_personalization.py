"""Formative verification of knowledge-based personalization."""

import json
from pathlib import Path

import pytest

from pydantic import ValidationError

from sa_dtag.personalization.knowledge_based import (
    KnowledgeBasedPersonalizer,
    PersonalizationContext,
    PersonalizationContextError,
)

from sa_dtag.schemas.state import DigitalTwinState

from sa_dtag.simulation.configuration import (
    load_domain_configuration,
)


ROOT = Path(__file__).resolve().parents[2]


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
def personalizer():
    return KnowledgeBasedPersonalizer()


def replace_context(context, **changes):

    data = context.model_dump(mode="python")
    data.update(changes)

    return PersonalizationContext.model_validate(data)


def activity_ids(activities):

    return tuple(
        activity.activity_id
        for activity in activities
    )


def test_default_ranking(
    personalizer, context, configuration, domain_id,
):

    ranked = personalizer.rank(
        context, configuration,
    )

    assert activity_ids(ranked) == (
        f"{domain_id}-EDU-001",
        f"{domain_id}-QUIZ-001",
        f"{domain_id}-REF-001",
        f"{domain_id}-CHK-001",
    )


def test_disabled_participation(
    personalizer, context, configuration,
):

    disabled = replace_context(
        context,
        participation_enabled=False,
    )

    assert personalizer.rank(
        disabled, configuration,
    ) == ()


def test_opt_out_respected(
    personalizer, context, configuration, domain_id,
):

    updated = replace_context(
        context,
        opted_out_activity_ids=(
            f"{domain_id}-REF-001",
        ),
    )

    ranked = personalizer.rank(
        updated, configuration,
    )

    assert f"{domain_id}-REF-001" not in activity_ids(
        ranked
    )


def test_preference_changes_ranking(
    personalizer, context, configuration, domain_id,
):

    updated = replace_context(
        context,
        preferred_activity_ids=(
            f"{domain_id}-CHK-001",
        ),
    )

    ranked = personalizer.rank(
        updated, configuration,
    )

    assert ranked[0].activity_id == (
        f"{domain_id}-CHK-001"
    )


def test_participation_history_adapts_ranking(
    personalizer, context, configuration, domain_id,
):

    updated = replace_context(
        context,
        state_version=2,
        previous_activity_ids=(
            f"{domain_id}-EDU-001",
        ),
    )

    ranked = personalizer.rank(
        updated, configuration,
    )

    assert ranked[0].activity_id == (
        f"{domain_id}-QUIZ-001"
    )


def test_repeated_participation_reduces_priority(
    personalizer, context, configuration, domain_id,
):

    updated = replace_context(
        context,
        previous_activity_ids=(
            f"{domain_id}-EDU-001",
            f"{domain_id}-EDU-001",
            f"{domain_id}-QUIZ-001",
        ),
    )

    ranked = personalizer.rank(
        updated, configuration,
    )

    assert ranked[0].activity_id == (
        f"{domain_id}-REF-001"
    )

    assert ranked[-1].activity_id == (
        f"{domain_id}-EDU-001"
    )


def test_restricted_activity_excluded_by_default(
    personalizer, context, configuration, domain_id,
):

    ranked = personalizer.rank(
        context, configuration,
    )

    assert f"{domain_id}-REM-001" not in activity_ids(
        ranked
    )


def test_restricted_reference_allows_consideration_only(
    personalizer, context, configuration, domain_id,
):

    reference = f"{domain_id}-REM-001"

    ranked = personalizer.rank(
        context,
        configuration,
        referenced_activity_ids=(reference,),
    )

    reminder = next(
        item for item in ranked
        if item.activity_id == reference
    )

    assert reminder.requires_authorization is True


def test_reference_does_not_override_opt_out(
    personalizer, context, configuration, domain_id,
):

    reference = f"{domain_id}-REM-001"

    updated = replace_context(
        context,
        opted_out_activity_ids=(reference,),
    )

    ranked = personalizer.rank(
        updated,
        configuration,
        referenced_activity_ids=(reference,),
    )

    assert reference not in activity_ids(ranked)


def test_unknown_reference_not_added_to_catalogue(
    personalizer, context, configuration,
):

    ranked = personalizer.rank(
        context,
        configuration,
        referenced_activity_ids=("UNKNOWN-ACTIVITY",),
    )

    assert len(ranked) == 4


def test_domain_mismatch_rejected(
    personalizer, context, configuration, domain_id,
):

    other_domain = (
        "UC02" if domain_id == "UC01" else "UC01"
    )

    changed = replace_context(
        context,
        domain_id=other_domain,
    )

    with pytest.raises(PersonalizationContextError):

        personalizer.rank(
            changed, configuration,
        )


def test_conflicting_preferences_rejected(
    context, domain_id,
):

    with pytest.raises(ValidationError):

        replace_context(
            context,
            opted_out_activity_ids=(
                f"{domain_id}-EDU-001",
            ),
        )


def test_ranking_is_deterministic(
    personalizer, context, configuration,
):

    first = personalizer.rank(
        context, configuration,
    )

    second = personalizer.rank(
        context, configuration,
    )

    assert first == second


def test_ranking_does_not_modify_context(
    personalizer, context, configuration,
):

    before = context.model_dump(mode="json")

    personalizer.rank(
        context, configuration,
    )

    assert context.model_dump(mode="json") == before


def test_state_projection(
    configuration, domain_id,
):

    path = (
        ROOT / "datasets/synthetic/generated/v1/"
        "initial_states.json"
    )

    records = json.loads(path.read_text())

    state = next(
        DigitalTwinState.model_validate(item)
        for item in records
        if item["profile"]["domain_id"] == domain_id
    )

    projected = PersonalizationContext.from_state(
        state
    )

    assert projected.patient_id == (
        state.profile.patient_id
    )

    assert projected.domain_id == domain_id

    assert projected.state_version == (
        state.state_version
    )

    fields = projected.model_dump()

    assert "clinical_relevant" not in fields

    assert "observations" not in fields

    assert "permissions" not in fields

    assert "restrictions" not in fields
