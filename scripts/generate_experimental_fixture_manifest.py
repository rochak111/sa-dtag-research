"""Generate and verify the draft experimental fixture manifest."""

import argparse
import hashlib
import json
import re

from collections import Counter
from pathlib import Path

from sa_dtag.schemas.requests import contract_digest

from sa_dtag.simulation.experimental_fixtures import (
    BASELINE_MANIFEST_SHA256,
    load_development_inputs,
)

from sa_dtag.simulation.experimental_outbound import (
    OUTBOUND_SCENARIO_IDS,
    build_outbound_fixture,
)

from sa_dtag.simulation.experimental_inbound import (
    SHARED_INBOUND_SCENARIO_IDS,
    build_shared_inbound_fixture,
)

from sa_dtag.simulation.experimental_enhanced import (
    ENHANCED_INBOUND_SCENARIO_IDS,
    build_enhanced_inbound_fixture,
)

from sa_dtag.simulation.experimental_enforcement import (
    ENFORCEMENT_SCENARIO_IDS,
    build_enforcement_fixture,
)

from sa_dtag.simulation.experimental_closed_loop import (
    CLOSED_LOOP_SCENARIO_IDS,
    build_closed_loop_fixture,
)


ROOT = Path(__file__).resolve().parents[1]

OUTPUT = (
    ROOT
    / "datasets/synthetic/experimental/draft_v1/manifest.json"
)

PROTOTYPE_COMMIT = (
    "6bd674e9989fe7bea4f527910ae0758b334d94ec"
)

DOMAINS = ("UC01", "UC02")

VARIANTS = ("B1", "P1")

REFERENCE_LABELS = {
    "VALID",
    "INVALID",
    "UNRESOLVED",
    "FAULT",
    "REPLAY",
    "NO_ACTION",
}

MODULE_GROUPS = (
    "fixtures",
    "outbound",
    "inbound",
    "enhanced",
    "enforcement",
    "closed_loop",
)

DOCUMENTS = (
    "SUMMATIVE_EVALUATION_PROTOCOL_DRAFT.md",
    "SUMMATIVE_SCENARIO_INVENTORY_DRAFT.md",
    "SUMMATIVE_ORACLE_DRAFT.md",
    "SUMMATIVE_METRICS_DRAFT.md",
    "EXPERIMENTAL_FIXTURE_BASELINE.md",
)

CONFIGURATIONS = (
    "configs/domains/uc01.yaml",
    "configs/domains/uc02.yaml",
    "configs/domains/shared_feedback_v1.yaml",
    "configs/policies/shared_rules_v1.yaml",
    "configs/policies/p1_enhanced_rules_v1.yaml",
    "configs/variants/b1_v1.yaml",
    "configs/variants/p1_v1.yaml",
)

BUILDERS = (
    (OUTBOUND_SCENARIO_IDS, build_outbound_fixture),

    (
        SHARED_INBOUND_SCENARIO_IDS,
        build_shared_inbound_fixture,
    ),

    (
        ENHANCED_INBOUND_SCENARIO_IDS,
        build_enhanced_inbound_fixture,
    ),

    (
        ENFORCEMENT_SCENARIO_IDS,
        build_enforcement_fixture,
    ),

    (
        CLOSED_LOOP_SCENARIO_IDS,
        build_closed_loop_fixture,
    ),
)


def require(condition, message):

    if not condition:

        raise ValueError(message)


def sha256_file(path):

    return hashlib.sha256(
        path.read_bytes()
    ).hexdigest()


def read_scenario_rows(path, columns):

    rows = {}

    for line in path.read_text(
        encoding="utf-8"
    ).splitlines():

        if not line.startswith("|"):

            continue

        cells = [
            cell.strip()
            for cell in line.strip().strip("|").split("|")
        ]

        if not re.fullmatch(
            r"[AB]-[A-Z]+-\d{2}",
            cells[0],
        ):

            continue

        require(
            len(cells) == columns,
            f"Invalid scenario row: {line}",
        )

        scenario_id = cells[0]

        require(
            scenario_id not in rows,
            f"Duplicate scenario: {scenario_id}",
        )

        rows[scenario_id] = cells[1:]

    return rows


def build_manifest():

    inputs = load_development_inputs(ROOT)

    inventory = read_scenario_rows(
        ROOT
        / "docs/methodology/SUMMATIVE_SCENARIO_INVENTORY_DRAFT.md",
        4,
    )

    oracle = read_scenario_rows(
        ROOT
        / "docs/methodology/SUMMATIVE_ORACLE_DRAFT.md",
        5,
    )

    scenario_ids = [
        scenario_id

        for identifiers, _ in BUILDERS

        for scenario_id in identifiers
    ]

    require(
        len(scenario_ids) == 63
        and len(set(scenario_ids)) == 63,
        "Unexpected scenario inventory",
    )

    require(
        set(inventory)
        == set(oracle)
        == set(scenario_ids),
        "Inventory, oracle and builder coverage differ",
    )

    fixtures = []

    reference_counts = Counter()

    group_counts = Counter()

    mode_counts = Counter()

    fresh_decisions = Counter()

    for identifiers, builder in BUILDERS:

        for scenario_id in identifiers:

            route, references, b1, p1 = oracle[
                scenario_id
            ]

            labels = [
                item.strip()
                for item in references.split(",")
            ]

            require(
                set(labels) <= REFERENCE_LABELS,
                f"Invalid reference classification: {scenario_id}",
            )

            steps = len(labels)

            require(
                len(b1.split(";")) == steps
                and len(p1.split(";")) == steps,
                f"Oracle step count mismatch: {scenario_id}",
            )

            mode = (
                "ISOLATED"
                if scenario_id.startswith("A-")
                else "CLOSED_LOOP"
            )

            family_group = scenario_id.rsplit("-", 1)[0]

            reference_counts.update(labels)

            group_counts[family_group] += 1

            mode_counts[mode] += steps

            for domain in DOMAINS:

                fixture = builder(
                    inputs,
                    scenario_id,
                    domain,
                )

                repeated = builder(
                    inputs,
                    scenario_id,
                    domain,
                )

                require(
                    fixture == repeated
                    and fixture.fixture_sha256
                    == repeated.fixture_sha256,
                    f"Nondeterministic fixture: {scenario_id}/{domain}",
                )

                require(
                    fixture.scenario_id == scenario_id
                    and fixture.domain_id == domain
                    and fixture.route == route,
                    f"Fixture identity mismatch: {scenario_id}/{domain}",
                )

                require(
                    "variant" not in type(fixture).model_fields,
                    "Fixture must be variant-independent",
                )

                plan = getattr(fixture, "plan", None)

                actual_steps = (
                    len(plan.steps)
                    if plan is not None
                    else 1
                )

                require(
                    actual_steps == steps,
                    f"Fixture step count mismatch: {scenario_id}/{domain}",
                )

                if domain == DOMAINS[0]:

                    if mode == "CLOSED_LOOP":

                        fresh_decisions[mode] += sum(
                            label not in {
                                "REPLAY",
                                "NO_ACTION",
                            }
                            for label in labels
                        )

                    elif scenario_id.startswith("A-ENF-"):

                        fresh_decisions[mode] += int(
                            fixture.registration_phase == "FOCAL"
                        )

                    else:

                        fresh_decisions[mode] += 1

                fixtures.append({
                    "scenario_id": scenario_id,
                    "domain_id": domain,
                    "mode": mode,
                    "route": route,
                    "focal_steps": steps,
                    "reference_classifications": labels,
                    "seed_sha256": fixture.seed.seed_sha256,
                    "fixture_sha256": fixture.fixture_sha256,
                    "plan_sha256": (
                        contract_digest(plan)
                        if plan is not None
                        else None
                    ),
                })

    require(
        len(fixtures) == 126,

        "Expected 126 domain-specific fixtures",
    )

    require(
        len({
            (
                item["scenario_id"],
                item["domain_id"],
            )

            for item in fixtures
        }) == 126,

        "Duplicate fixture identity",
    )

    require(
        len({
            item["fixture_sha256"]

            for item in fixtures
        }) == 126,

        "Duplicate fixture digest",
    )

    require(
        dict(group_counts) == {
            "A-OUT": 14,
            "A-IN": 15,
            "A-ENH": 13,
            "A-ENF": 14,
            "B-LOOP": 7,
        },

        "Scenario group count mismatch",
    )

    require(
        dict(mode_counts) == {
            "ISOLATED": 56,
            "CLOSED_LOOP": 19,
        },

        "Focal-step count mismatch",
    )

    require(
        dict(reference_counts) == {
            "VALID": 22,
            "INVALID": 36,
            "UNRESOLVED": 11,
            "FAULT": 3,
            "REPLAY": 2,
            "NO_ACTION": 1,
        },

        "Reference denominator mismatch",
    )

    require(
        dict(fresh_decisions) == {
            "ISOLATED": 44,
            "CLOSED_LOOP": 17,
        },

        "Fresh decision denominator mismatch",
    )

    different_expectations = sum(
        row[2] != row[3]
        for row in oracle.values()
    )

    require(
        different_expectations == 16,
        "Unexpected comparative oracle inventory",
    )

    tracked_inputs = [
        *CONFIGURATIONS,

        *[
            f"docs/methodology/{name}"
            for name in DOCUMENTS
        ],

        *[
            f"src/sa_dtag/simulation/experimental_{name}.py"
            for name in MODULE_GROUPS
        ],

        *[
            f"tests/integration/test_experimental_{name}.py"
            for name in MODULE_GROUPS
        ],

        "scripts/generate_experimental_fixture_manifest.py",

        "pyproject.toml",

        "datasets/synthetic/generated/v1/manifest.json",
    ]

    file_hashes = {
        name: sha256_file(ROOT / name)

        for name in sorted(tracked_inputs)
    }

    return {
        "manifest_id": "SA-DTAG-EXPERIMENT-FIXTURES-DRAFT-V1",

        "manifest_version": "v1",

        "status": "FROZEN_FOR_SUMMATIVE_EXECUTION",

        "purpose": "EXPERIMENTAL_FIXTURE_PREPARATION",

        "prototype_checkpoint": "v0.5.0-prototype",

        "prototype_commit": PROTOTYPE_COMMIT,

        "dataset_manifest_sha256": (
            BASELINE_MANIFEST_SHA256
        ),

        "synthetic_only": True,

        "contains_real_patient_data": False,

        "contains_experimental_results": False,

        "summative_freeze": True,

        "domains": list(DOMAINS),

        "variants": list(VARIANTS),

        "scenario_families": 63,

        "scenario_family_counts": dict(group_counts),

        "domain_specific_fixtures": 126,

        "planned_evaluation_cells": 252,

        "focal_steps_per_domain_variant": (
            dict(mode_counts)
        ),

        "planned_focal_observations": 300,

        "reference_counts_per_domain_variant": (
            dict(reference_counts)
        ),

        "fresh_decisions_per_domain_variant": (
            dict(fresh_decisions)
        ),

        "planned_fresh_decisions": 244,

        "families_with_different_variant_expectations": (
            different_expectations
        ),

        "file_sha256": file_hashes,

        "fixtures": fixtures,
    }


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--check",
        action="store_true",
    )

    args = parser.parse_args()

    manifest = build_manifest()

    payload = (
        json.dumps(
            manifest,
            indent=2,
            sort_keys=True,
            allow_nan=False,
            ensure_ascii=False,
        )
        + "\n"
    ).encode("utf-8")

    if OUTPUT.exists():

        require(
            OUTPUT.read_bytes() == payload,
            "Existing manifest differs; review changes before replacement",
        )

    elif args.check:

        raise FileNotFoundError(
            "Experimental fixture manifest is missing"
        )

    else:

        OUTPUT.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        OUTPUT.write_bytes(payload)

    print("===== CONSOLIDATED EXPERIMENTAL FIXTURE INVENTORY =====")

    for group, count in manifest[
        "scenario_family_counts"
    ].items():

        print(f"{group:12} {count}")

    print()

    print("Scenario families:", manifest["scenario_families"])

    print(
        "Domain-specific fixtures:",
        manifest["domain_specific_fixtures"],
    )

    print(
        "Planned evaluation cells:",
        manifest["planned_evaluation_cells"],
    )

    print(
        "Planned focal observations:",
        manifest["planned_focal_observations"],
    )

    print(
        "Planned fresh decisions:",
        manifest["planned_fresh_decisions"],
    )

    print(
        "Hashed input files:",
        len(manifest["file_sha256"]),
    )

    print(
        "Manifest:",
        OUTPUT.relative_to(ROOT),
    )

    print("Manifest SHA-256:", sha256_file(OUTPUT))

    print("\nEXPERIMENTAL FIXTURE MANIFEST VERIFIED")

    print("Freeze status:", manifest["status"])

    print("Summative experimental execution not performed.")


if __name__ == "__main__":

    main()
