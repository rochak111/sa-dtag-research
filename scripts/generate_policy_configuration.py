"""Generate declarative policy configurations from the research plan."""

import argparse

from pathlib import Path

import yaml

from sa_dtag.schemas.governance import PolicyRule

from sa_dtag.schemas.policy_config import (
    PolicyCatalogue,
    PolicyVariantConfiguration,
)


ROOT = Path(__file__).resolve().parents[1]

PLAN = (
    ROOT
    / "docs"
    / "architecture"
    / "GOVERNANCE_POLICY_IMPLEMENTATION_PLAN.md"
)


def read_rule_definitions():

    shared = []

    enhanced = []

    for line in PLAN.read_text().splitlines():

        if not line.startswith("| R-"):
            continue

        fields = [
            field.strip()
            for field in line.strip("|").split("|")
        ]

        if len(fields) != 8:

            raise ValueError(
                f"Invalid policy mapping row: {line}"
            )

        (
            rule_id,
            policy_id,
            applicability_key,
            condition_key,
            effect,
            failure,
            unknown,
            variant,
        ) = fields

        if policy_id.startswith("POL-OUT-"):

            direction = "OUTBOUND"

        elif policy_id.startswith("POL-IN-"):

            direction = "INBOUND"

        elif policy_id.startswith("POL-COM-"):

            direction = "COMMON"

        else:

            raise ValueError(
                f"Unknown logical policy: {policy_id}"
            )

        rule = {
            "rule_id": rule_id,
            "policy_id": policy_id,
            "policy_version": "v1",
            "direction": direction,
            "applicability_key": applicability_key,
            "condition_key": condition_key,
            "effect": effect,
            "mandatory_applicability": True,
            "unknown_outcome": unknown,
            "reason_code": condition_key.upper(),
        }

        if failure != "-":

            rule["failure_outcome"] = failure

        if rule_id == "R-OUT-006-FRESH":

            rule["parameters"] = [
                {
                    "name": "candidate_max_age_seconds",
                    "value": 900,
                }
            ]

        PolicyRule.model_validate(rule)

        if variant == "BOTH":

            shared.append(rule)

        elif variant == "P1":

            enhanced.append(rule)

        else:

            raise ValueError(
                f"Unexpected policy variant: {variant}"
            )

    identifiers = [
        rule["rule_id"]
        for rule in (*shared, *enhanced)
    ]

    if len(identifiers) != len(set(identifiers)):

        raise ValueError(
            "Duplicate rule identity in implementation plan"
        )

    if len(shared) != 22 or len(enhanced) != 6:

        raise ValueError(
            "Expected 22 shared and six enhanced rules"
        )

    return shared, enhanced


def yaml_bytes(document):

    return yaml.safe_dump(
        document,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    ).encode("utf-8")


def build_configurations():

    shared, enhanced = read_rule_definitions()

    shared_catalogue = {
        "catalogue_id": "SA-DTAG-SHARED",
        "catalogue_version": "v1",
        "rules": shared,
    }

    enhanced_catalogue = {
        "catalogue_id": "SA-DTAG-P1-ENHANCED",
        "catalogue_version": "v1",
        "rules": enhanced,
    }

    shared_reference = {
        "catalogue_id": "SA-DTAG-SHARED",
        "catalogue_version": "v1",
    }

    enhanced_reference = {
        "catalogue_id": "SA-DTAG-P1-ENHANCED",
        "catalogue_version": "v1",
    }

    b1 = {
        "policy_set_id": "SA-DTAG-B1",
        "policy_set_version": "v1",
        "variant": "B1",
        "catalogues": [
            shared_reference,
        ],
    }

    p1 = {
        "policy_set_id": "SA-DTAG-P1",
        "policy_set_version": "v1",
        "variant": "P1",
        "catalogues": [
            shared_reference,
            enhanced_reference,
        ],
    }

    PolicyCatalogue.model_validate(
        shared_catalogue
    )

    PolicyCatalogue.model_validate(
        enhanced_catalogue
    )

    PolicyVariantConfiguration.model_validate(b1)

    PolicyVariantConfiguration.model_validate(p1)

    return {
        "configs/policies/shared_rules_v1.yaml": (
            yaml_bytes(shared_catalogue)
        ),
        "configs/policies/p1_enhanced_rules_v1.yaml": (
            yaml_bytes(enhanced_catalogue)
        ),
        "configs/variants/b1_v1.yaml": yaml_bytes(b1),
        "configs/variants/p1_v1.yaml": yaml_bytes(p1),
    }


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify existing configurations without writing",
    )

    args = parser.parse_args()

    files = build_configurations()

    for relative_path, payload in files.items():

        destination = ROOT / relative_path

        if destination.exists():

            if destination.read_bytes() != payload:

                raise FileExistsError(
                    f"Configuration differs from plan: "
                    f"{relative_path}. Review before replacement."
                )

        elif args.check:

            raise FileNotFoundError(relative_path)

    if not args.check:

        for relative_path, payload in files.items():

            destination = ROOT / relative_path

            destination.parent.mkdir(
                parents=True,
                exist_ok=True,
            )

            if not destination.exists():

                destination.write_bytes(payload)

    print("===== POLICY CONFIGURATION INVENTORY =====")

    print("Shared rules: 22")
    print("P1-only rules: 6")
    print("B1 total: 22")
    print("P1 total: 28")

    print("\n===== CONFIGURATION FILES =====")

    for path in files:

        print(path)

    print("\nPOLICY CONFIGURATION VERIFIED")


if __name__ == "__main__":

    main()
