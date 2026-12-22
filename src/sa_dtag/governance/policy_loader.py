"""Strict loading and composition of declarative policy sets."""

from pathlib import Path

import yaml

from sa_dtag.schemas.common import PolicyEffect

from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    PolicyDirection,
    PolicySet,
)

from sa_dtag.schemas.policy_config import (
    PolicyCatalogue,
    PolicyVariantConfiguration,
)

from sa_dtag.simulation.configuration import (
    load_yaml_mapping,
)


class PolicyConfigurationError(RuntimeError):
    """Policy configuration is unavailable or inconsistent."""


SHARED_CONDITIONS = {
    "R-OUT-001-PERMIT": "activity_eligible",
    "R-OUT-001-REQUIRE": "activity_eligible",
    "R-OUT-002-PROHIBIT": "participation_prohibited",
    "R-OUT-003-REQUIRE": "outbound_authorization_valid",
    "R-OUT-004-PROHIBIT": "explicit_restriction_applies",
    "R-OUT-005-COMPLETE": "recommendation_information_complete",
    "R-OUT-005-SOURCE": "outbound_source_valid",
    "R-OUT-006-ORDER": "recommendation_time_order_valid",
    "R-OUT-006-FRESH": "recommendation_fresh",
    "R-IN-001-PERMIT": "transition_eligible",
    "R-IN-001-REQUIRE": "transition_eligible",
    "R-IN-002-SOURCE": "inbound_source_valid",
    "R-IN-004-ORDER": "feedback_time_order_valid",
    "R-IN-005-BASIC": "basic_authorization_valid",
    "R-IN-006-PROHIBIT": "state_separation_violated",
    "R-IN-007-REQUIRE": "operation_is_new",
    "R-IN-008-REQUIRE": "state_version_matches",
    "R-IN-009-BASIC": "shared_feedback_information_complete",
    "R-COM-001-REQUIRE": "active_policy_set_available",
    "R-COM-002-REQUIRE": "request_context_consistent",
    "R-COM-003-REQUIRE": "decision_trace_context_available",
    "R-COM-004-REQUIRE": "exact_request_binding_available",
}


ENHANCED_CONDITIONS = {
    "R-IN-002-EVIDENCE": "evidence_provenance_valid",
    "R-IN-003-INVALID": "verification_invalid_or_conflicting",
    "R-IN-003-VERIFY": "verification_context_valid",
    "R-IN-004-FRESH": "feedback_evidence_fresh",
    "R-IN-005-SCOPE": "exact_authorization_scope_valid",
    "R-IN-009-ENHANCED": "enhanced_feedback_information_complete",
}


SHARED_REFERENCE = (
    "SA-DTAG-SHARED",
    "v1",
)

ENHANCED_REFERENCE = (
    "SA-DTAG-P1-ENHANCED",
    "v1",
)


CATALOGUE_FILES = {
    SHARED_REFERENCE: (
        "configs/policies/shared_rules_v1.yaml"
    ),
    ENHANCED_REFERENCE: (
        "configs/policies/p1_enhanced_rules_v1.yaml"
    ),
}


VARIANT_FILES = {
    ExperimentalVariant.B1: (
        "configs/variants/b1_v1.yaml"
    ),
    ExperimentalVariant.P1: (
        "configs/variants/p1_v1.yaml"
    ),
}


def require(condition, message):

    if not condition:

        raise PolicyConfigurationError(message)


def read_configuration(path, schema):

    try:

        mapping = load_yaml_mapping(path)

        return schema.model_validate(mapping)

    except (
        OSError,
        ValueError,
        TypeError,
        yaml.YAMLError,
    ) as exc:

        raise PolicyConfigurationError(
            f"Cannot load policy configuration: {path.name}: {exc}"
        ) from exc


def expected_effect(rule_id):

    if rule_id.endswith("-PERMIT"):

        return PolicyEffect.PERMIT

    if (
        rule_id.endswith("-PROHIBIT")
        or rule_id == "R-IN-003-INVALID"
    ):

        return PolicyEffect.PROHIBIT

    return PolicyEffect.REQUIRE


def validate_catalogue(
    catalogue,
    reference,
):

    require(
        (
            catalogue.catalogue_id,
            catalogue.catalogue_version,
        ) == reference,
        "Policy catalogue identity or version mismatch",
    )

    enhanced = reference == ENHANCED_REFERENCE

    expected = (
        ENHANCED_CONDITIONS
        if enhanced
        else SHARED_CONDITIONS
    )

    actual_ids = tuple(
        rule.rule_id
        for rule in catalogue.rules
    )

    require(
        actual_ids == tuple(expected),
        "Policy catalogue rule inventory mismatch",
    )

    for rule in catalogue.rules:

        require(
            rule.condition_key
            == expected[rule.rule_id],
            f"Policy condition mismatch: {rule.rule_id}",
        )

        direction = (
            PolicyDirection.OUTBOUND
            if rule.rule_id.startswith("R-OUT-")
            else PolicyDirection.INBOUND
            if rule.rule_id.startswith("R-IN-")
            else PolicyDirection.COMMON
        )

        logical_policy_id = (
            "POL-"
            + "-".join(rule.rule_id.split("-")[1:3])
        )

        require(
            rule.direction == direction
            and rule.policy_id.value == logical_policy_id,
            f"Logical policy mapping mismatch: {rule.rule_id}",
        )

        if rule.rule_id == "R-OUT-003-REQUIRE":

            applicability = "restricted_activity"

        elif (
            enhanced
            or rule.rule_id == "R-IN-005-BASIC"
        ):

            applicability = "restricted_feedback"

        else:

            applicability = "always"

        require(
            rule.applicability_key == applicability
            and rule.mandatory_applicability is True,
            f"Policy applicability mismatch: {rule.rule_id}",
        )

        require(
            rule.effect == expected_effect(rule.rule_id),
            f"Policy effect mismatch: {rule.rule_id}",
        )

        require(
            rule.policy_version == "v1"
            and rule.domain_id is None
            and rule.action is None,
            f"Policy version or scope mismatch: {rule.rule_id}",
        )

        if rule.rule_id == "R-OUT-006-FRESH":

            require(
                len(rule.parameters) == 1
                and rule.parameters[0].name
                == "candidate_max_age_seconds"
                and type(rule.parameters[0].value) is int
                and rule.parameters[0].value > 0,
                "Invalid candidate freshness parameter",
            )

        else:

            require(
                not rule.parameters,
                f"Unexpected policy parameters: {rule.rule_id}",
            )


def load_policy_set(
    repo_root: Path,
    variant: ExperimentalVariant | str,
) -> PolicySet:

    try:

        variant = ExperimentalVariant(variant)

    except ValueError as exc:

        raise PolicyConfigurationError(
            "Unsupported experimental variant"
        ) from exc

    configuration = read_configuration(
        repo_root / VARIANT_FILES[variant],
        PolicyVariantConfiguration,
    )

    require(
        configuration.variant == variant
        and configuration.policy_set_id
        == f"SA-DTAG-{variant.value}"
        and configuration.policy_set_version == "v1",
        "Policy variant identity mismatch",
    )

    expected_references = (
        (SHARED_REFERENCE,)
        if variant == ExperimentalVariant.B1
        else (
            SHARED_REFERENCE,
            ENHANCED_REFERENCE,
        )
    )

    actual_references = tuple(
        (
            reference.catalogue_id,
            reference.catalogue_version,
        )
        for reference in configuration.catalogues
    )

    require(
        actual_references == expected_references,
        "Policy variant catalogue composition mismatch",
    )

    rules = []

    for reference in actual_references:

        catalogue = read_configuration(
            repo_root / CATALOGUE_FILES[reference],
            PolicyCatalogue,
        )

        validate_catalogue(
            catalogue,
            reference,
        )

        rules.extend(catalogue.rules)

    return PolicySet(
        policy_set_id=configuration.policy_set_id,
        policy_set_version=configuration.policy_set_version,
        variant=configuration.variant,
        rules=tuple(rules),
    )
