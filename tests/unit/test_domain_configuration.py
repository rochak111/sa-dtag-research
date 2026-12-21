"""Formative tests for healthcare domain configurations."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from sa_dtag.schemas.domain import (
    DomainConfiguration,
    FeedbackCatalogue,
    LoadedDomainConfiguration,
)

from sa_dtag.simulation.configuration import (
    load_domain_configuration,
    load_yaml_mapping,
)


ROOT = Path(__file__).resolve().parents[2]

DOMAIN_DIR = ROOT / "configs" / "domains"

UC01 = DOMAIN_DIR / "uc01.yaml"
UC02 = DOMAIN_DIR / "uc02.yaml"
SHARED = DOMAIN_DIR / "shared_feedback_v1.yaml"


def load_uc01():
    return load_domain_configuration(UC01, SHARED)


def load_uc02():
    return load_domain_configuration(UC02, SHARED)


def test_uc01_loads():

    configuration = load_uc01()

    assert configuration.domain.domain_id == "UC01"
    assert len(configuration.domain.activities) == 5


def test_uc02_loads():

    configuration = load_uc02()

    assert configuration.domain.domain_id == "UC02"
    assert len(configuration.domain.activities) == 5


def test_ten_unique_activity_identifiers():

    activities = (
        load_uc01().domain.activities
        + load_uc02().domain.activities
    )

    assert len(activities) == 10
    assert len({item.activity_id for item in activities}) == 10


def test_matched_domain_activity_categories():

    first = {
        item.comparison_key: item.kind
        for item in load_uc01().domain.activities
    }

    second = {
        item.comparison_key: item.kind
        for item in load_uc02().domain.activities
    }

    assert first == second


def test_matched_domain_reward_points():

    first = {
        item.comparison_key: item.reward_points
        for item in load_uc01().domain.activities
    }

    second = {
        item.comparison_key: item.reward_points
        for item in load_uc02().domain.activities
    }

    assert first == second


def test_both_domains_have_authorized_reminder():

    for configuration in (load_uc01(), load_uc02()):

        reminders = [
            item
            for item in configuration.domain.activities
            if item.kind.value == "AUTHORIZED_REMINDER"
        ]

        assert len(reminders) == 1
        assert reminders[0].requires_authorization is True


def test_domains_share_feedback_catalogue():

    assert (
        load_uc01().feedback_catalogue
        == load_uc02().feedback_catalogue
    )


def test_five_configured_feedback_kinds():

    definitions = load_uc01().feedback_catalogue.definitions

    assert len(definitions) == 5


def test_non_synthetic_domain_rejected():

    data = load_uc01().domain.model_dump(mode="json")
    data["synthetic_only"] = False

    with pytest.raises(ValidationError):
        DomainConfiguration.model_validate(data)


def test_duplicate_activity_identifier_rejected():

    data = load_uc01().domain.model_dump(mode="json")

    data["activities"][1]["activity_id"] = (
        data["activities"][0]["activity_id"]
    )

    with pytest.raises(ValidationError):
        DomainConfiguration.model_validate(data)


def test_duplicate_comparison_key_rejected():

    data = load_uc01().domain.model_dump(mode="json")

    data["activities"][1]["comparison_key"] = (
        data["activities"][0]["comparison_key"]
    )

    with pytest.raises(ValidationError):
        DomainConfiguration.model_validate(data)


def test_duplicate_selection_rank_rejected():

    data = load_uc01().domain.model_dump(mode="json")

    data["activities"][1]["selection_rank"] = 1

    with pytest.raises(ValidationError):
        DomainConfiguration.model_validate(data)


def test_negative_activity_reward_rejected():

    data = load_uc01().domain.model_dump(mode="json")
    data["activities"][0]["reward_points"] = -1

    with pytest.raises(ValidationError):
        DomainConfiguration.model_validate(data)


def test_engagement_feedback_cannot_configure_clinical_update():

    data = load_uc01().feedback_catalogue.model_dump(
        mode="json"
    )

    data["definitions"][0]["allowed_operations"][0][
        "category"
    ] = "CLINICAL_RELEVANT"

    with pytest.raises(ValidationError):
        FeedbackCatalogue.model_validate(data)


def test_restricted_feedback_requires_basic_authorization():

    data = load_uc01().feedback_catalogue.model_dump(
        mode="json"
    )

    data["definitions"][2][
        "requires_basic_authorization"
    ] = False

    with pytest.raises(ValidationError):
        FeedbackCatalogue.model_validate(data)


def test_verification_cannot_omit_evidence_requirement():

    data = load_uc01().feedback_catalogue.model_dump(
        mode="json"
    )

    data["definitions"][2]["enhanced_requirements"][
        "evidence_required"
    ] = False

    with pytest.raises(ValidationError):
        FeedbackCatalogue.model_validate(data)


def test_feedback_catalogue_version_mismatch():

    loaded = load_uc01()

    data = loaded.domain.model_dump(mode="json")
    data["feedback_catalogue_version"] = "v2"

    domain = DomainConfiguration.model_validate(data)

    with pytest.raises(ValidationError):
        LoadedDomainConfiguration(
            domain=domain,
            feedback_catalogue=loaded.feedback_catalogue,
        )


def test_duplicate_yaml_keys_rejected(tmp_path):

    file = tmp_path / "duplicate.yaml"

    file.write_text(
        "domain_id: UC01\ndomain_id: UC02\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        load_yaml_mapping(file)
