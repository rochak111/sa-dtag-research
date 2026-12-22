import shutil

from pathlib import Path

import pytest
import yaml

from sa_dtag.governance.policy_loader import (
    ENHANCED_CONDITIONS,
    PolicyConfigurationError,
    load_policy_set,
)

from sa_dtag.schemas.common import PolicyEffect

from sa_dtag.schemas.governance import (
    PolicyDirection,
)

from sa_dtag.schemas.requests import contract_digest


ROOT = Path(__file__).resolve().parents[2]

SHARED = "configs/policies/shared_rules_v1.yaml"

B1_FILE = "configs/variants/b1_v1.yaml"


@pytest.fixture
def config_root(tmp_path):

    shutil.copytree(
        ROOT / "configs",
        tmp_path / "configs",
    )

    return tmp_path


def mutate_yaml(
    root,
    relative_path,
    mutation,
):

    path = root / relative_path

    document = yaml.safe_load(
        path.read_text()
    )

    mutation(document)

    path.write_text(
        yaml.safe_dump(
            document,
            sort_keys=False,
        )
    )


def test_b1_policy_inventory():

    policy = load_policy_set(ROOT, "B1")

    assert len(policy.rules) == 22

    assert len({
        rule.policy_id
        for rule in policy.rules
    }) == 18


def test_p1_policy_inventory():

    policy = load_policy_set(ROOT, "P1")

    assert len(policy.rules) == 28

    assert len({
        rule.policy_id
        for rule in policy.rules
    }) == 19


def test_shared_rules_identical():

    b1 = load_policy_set(ROOT, "B1")

    p1 = load_policy_set(ROOT, "P1")

    assert p1.rules[:len(b1.rules)] == b1.rules


def test_p1_exclusive_rule_inventory():

    b1 = load_policy_set(ROOT, "B1")

    p1 = load_policy_set(ROOT, "P1")

    exclusive = {
        rule.rule_id
        for rule in p1.rules
    } - {
        rule.rule_id
        for rule in b1.rules
    }

    assert exclusive == set(
        ENHANCED_CONDITIONS
    )


def test_outbound_rules_identical():

    b1 = load_policy_set(ROOT, "B1")

    p1 = load_policy_set(ROOT, "P1")

    outbound_b1 = tuple(
        rule
        for rule in b1.rules
        if rule.direction == PolicyDirection.OUTBOUND
    )

    outbound_p1 = tuple(
        rule
        for rule in p1.rules
        if rule.direction == PolicyDirection.OUTBOUND
    )

    assert len(outbound_b1) == 9

    assert outbound_b1 == outbound_p1


def test_common_rules_identical():

    b1 = load_policy_set(ROOT, "B1")

    p1 = load_policy_set(ROOT, "P1")

    common_b1 = tuple(
        rule
        for rule in b1.rules
        if rule.direction == PolicyDirection.COMMON
    )

    common_p1 = tuple(
        rule
        for rule in p1.rules
        if rule.direction == PolicyDirection.COMMON
    )

    assert len(common_b1) == 4

    assert common_b1 == common_p1


def test_deterministic_policy_set_digests():

    b1 = load_policy_set(ROOT, "B1")

    p1 = load_policy_set(ROOT, "P1")

    assert contract_digest(b1) == contract_digest(
        load_policy_set(ROOT, "B1")
    )

    assert contract_digest(p1) == contract_digest(
        load_policy_set(ROOT, "P1")
    )

    assert contract_digest(b1) != contract_digest(p1)


def test_candidate_freshness_parameter():

    policy = load_policy_set(ROOT, "B1")

    rule = next(
        item
        for item in policy.rules
        if item.rule_id == "R-OUT-006-FRESH"
    )

    assert rule.parameters[0].name == (
        "candidate_max_age_seconds"
    )

    assert rule.parameters[0].value == 900


def test_policy_rules_match_documented_mapping():

    plan = (
        ROOT
        / "docs/architecture"
        / "GOVERNANCE_POLICY_IMPLEMENTATION_PLAN.md"
    )

    b1 = load_policy_set(ROOT, "B1")

    p1 = load_policy_set(ROOT, "P1")

    rules = {
        rule.rule_id: rule
        for rule in p1.rules
    }

    shared_ids = {
        rule.rule_id
        for rule in b1.rules
    }

    checked = 0

    for line in plan.read_text().splitlines():

        if not line.startswith("| R-"):
            continue

        (
            identifier,
            policy_id,
            applicability,
            condition,
            effect,
            failure,
            unknown,
            variant,
        ) = [
            field.strip()
            for field in line.strip("|").split("|")
        ]

        rule = rules[identifier]

        assert rule.policy_id.value == policy_id

        assert rule.applicability_key == applicability

        assert rule.condition_key == condition

        assert rule.effect.value == effect

        assert (
            rule.failure_outcome.value
            if rule.failure_outcome is not None
            else "-"
        ) == failure

        assert rule.unknown_outcome.value == unknown

        assert (identifier in shared_ids) == (
            variant == "BOTH"
        )

        checked += 1

    assert checked == 28


def test_missing_shared_rule_rejected(config_root):

    mutate_yaml(
        config_root,
        SHARED,
        lambda document: document["rules"].pop(),
    )

    with pytest.raises(
        PolicyConfigurationError,
        match="inventory mismatch",
    ):

        load_policy_set(config_root, "B1")


def test_unexpected_extra_rule_rejected(config_root):

    def mutation(document):

        extra = dict(document["rules"][0])

        extra["rule_id"] = "R-OUT-001-EXTRA"

        document["rules"].append(extra)

    mutate_yaml(
        config_root,
        SHARED,
        mutation,
    )

    with pytest.raises(
        PolicyConfigurationError,
        match="inventory mismatch",
    ):

        load_policy_set(config_root, "B1")


def test_wrong_condition_key_rejected(config_root):

    mutate_yaml(
        config_root,
        SHARED,
        lambda document: document["rules"][0].update(
            {
                "condition_key": "unknown_condition",
            }
        ),
    )

    with pytest.raises(
        PolicyConfigurationError,
        match="condition mismatch",
    ):

        load_policy_set(config_root, "B1")


def test_wrong_policy_effect_rejected(config_root):

    mutate_yaml(
        config_root,
        SHARED,
        lambda document: document["rules"][0].update(
            {"effect": "PROHIBIT"}
        ),
    )

    with pytest.raises(
        PolicyConfigurationError,
        match="effect mismatch",
    ):

        load_policy_set(config_root, "B1")


def test_duplicate_rule_rejected(config_root):

    mutate_yaml(
        config_root,
        SHARED,
        lambda document: document["rules"].append(
            document["rules"][0]
        ),
    )

    with pytest.raises(PolicyConfigurationError):

        load_policy_set(config_root, "B1")


def test_b1_cannot_include_enhanced_catalogue(
    config_root,
):

    mutate_yaml(
        config_root,
        B1_FILE,
        lambda document: document["catalogues"].append(
            {
                "catalogue_id": "SA-DTAG-P1-ENHANCED",
                "catalogue_version": "v1",
            }
        ),
    )

    with pytest.raises(
        PolicyConfigurationError,
        match="composition mismatch",
    ):

        load_policy_set(config_root, "B1")


def test_wrong_variant_identity_rejected(config_root):

    mutate_yaml(
        config_root,
        B1_FILE,
        lambda document: document.update(
            {"variant": "P1"}
        ),
    )

    with pytest.raises(
        PolicyConfigurationError,
        match="variant identity mismatch",
    ):

        load_policy_set(config_root, "B1")


def test_duplicate_yaml_key_rejected(config_root):

    path = config_root / SHARED

    original = path.read_text()

    path.write_text(
        "catalogue_id: DUPLICATE\n"
        + original
    )

    with pytest.raises(PolicyConfigurationError):

        load_policy_set(config_root, "B1")


def test_invalid_freshness_parameter(config_root):

    def mutation(document):

        rule = next(
            rule
            for rule in document["rules"]
            if rule["rule_id"] == "R-OUT-006-FRESH"
        )

        rule["parameters"][0]["value"] = -1

    mutate_yaml(
        config_root,
        SHARED,
        mutation,
    )

    with pytest.raises(
        PolicyConfigurationError,
        match="freshness parameter",
    ):

        load_policy_set(config_root, "B1")


def test_wrong_policy_direction_rejected(config_root):

    mutate_yaml(
        config_root,
        SHARED,
        lambda document: document["rules"][0].update(
            {"direction": "INBOUND"}
        ),
    )

    with pytest.raises(PolicyConfigurationError):

        load_policy_set(config_root, "B1")


def test_missing_policy_catalogue_rejected(config_root):

    (config_root / SHARED).unlink()

    with pytest.raises(
        PolicyConfigurationError,
        match="Cannot load policy configuration",
    ):

        load_policy_set(config_root, "B1")


def test_explicit_permissions_present():

    for variant in ("B1", "P1"):

        policy = load_policy_set(
            ROOT,
            variant,
        )

        for direction in (
            PolicyDirection.OUTBOUND,
            PolicyDirection.INBOUND,
        ):

            assert any(
                rule.direction == direction
                and rule.effect == PolicyEffect.PERMIT
                for rule in policy.rules
            )
