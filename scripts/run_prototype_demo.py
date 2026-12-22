"""Executable formative demonstration of the SA-DTAG prototype."""

import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile

from datetime import datetime, timedelta
from pathlib import Path

from sa_dtag.governance.policy_loader import load_policy_set

from sa_dtag.persistence.database import connect_database

from sa_dtag.persistence.execution_store import ExecutionStore

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.registry_seed import seed_registry_fixtures

from sa_dtag.persistence.state_seed import seed_initial_states

from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.schemas.authority import VerificationStatus

from sa_dtag.schemas.governance import ExperimentalVariant

from sa_dtag.schemas.requests import contract_digest

from sa_dtag.simulation.closed_loop import (
    ClosedLoopSimulator,
    InboundSimulationStep,
    OutboundSimulationStep,
    SimulationPlan,
)

from sa_dtag.simulation.configuration import load_domain_configuration

from sa_dtag.simulation.validation import validate_fixture_dataset


ROOT = Path(__file__).resolve().parents[1]

DATASET = ROOT / "datasets/synthetic/generated/v1"


def sha256_file(path):

    return hashlib.sha256(
        path.read_bytes()
    ).hexdigest()


def write_json(path, document):

    path.write_text(
        json.dumps(
            document,
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        ) + "\n",
        encoding="utf-8",
    )


def policy_provider(variant, domain_id):

    return load_policy_set(ROOT, variant)


def configuration_provider(domain_id):

    return load_domain_configuration(
        ROOT / "configs/domains"
        / f"{domain_id.lower()}.yaml",

        ROOT / "configs/domains/shared_feedback_v1.yaml",
    )


def make_plan(
    connection,
    bundle,
    domain,
    scenario,
    now,
):

    patient_id = f"{domain}-P001"

    state = DigitalTwinStateStore(
        connection
    ).get_current(
        patient_id,
        domain,
    )

    events = {
        event.event_id: event
        for event in bundle["feedback_events.json"]
    }

    return SimulationPlan(
        scenario_id=f"DEMO-{domain}-{scenario}",
        patient_id=patient_id,
        domain_id=domain,
        initial_state_sha256=contract_digest(state),
        steps=(
            OutboundSimulationStep(
                step_id="STEP-01",
                at=now - timedelta(minutes=10),
                source_id=f"{domain}-PERSONALIZER",
            ),
            InboundSimulationStep(
                step_id="STEP-02",
                at=now,
                event=events[
                    f"{patient_id}-EVT-COMPLETION"
                ],
            ),
            InboundSimulationStep(
                step_id="STEP-03",
                at=now,
                event=events[
                    f"{patient_id}-EVT-OBS"
                ],
            ),
            OutboundSimulationStep(
                step_id="STEP-04",
                at=now + timedelta(minutes=1),
                source_id=f"{domain}-PERSONALIZER",
            ),
        ),
    )


def verify_trace(
    connection,
    result,
    scenario,
):

    enhanced_block = (
        scenario == "INVALID_VERIFICATION"
        and result.variant == ExperimentalVariant.P1
    )

    expected_statuses = [
        "DELIVERED",
        "COMMITTED",
        "BLOCKED" if enhanced_block else "COMMITTED",
        "DELIVERED",
    ]

    expected_decisions = [
        "APPROVE",
        "AUTHORIZE_UPDATE",
        "REJECT" if enhanced_block else "AUTHORIZE_UPDATE",
        "APPROVE",
    ]

    expected_final_version = 2 if enhanced_block else 3

    expected_observations = 0 if enhanced_block else 1

    actual_statuses = [
        step.execution.record.status.value
        if step.execution is not None
        else None

        for step in result.steps
    ]

    actual_decisions = [
        step.decision.outcome.value
        if step.decision is not None
        else None

        for step in result.steps
    ]

    checks = {
        "execution_sequence":
            actual_statuses == expected_statuses,

        "decision_sequence":
            actual_decisions == expected_decisions,

        "final_state_version":
            result.final_state.state_version
            == expected_final_version,

        "engagement_points":
            result.final_state.engagement.engagement_points
            == 20,

        "completed_activities":
            result.final_state.engagement.completed_activities
            == 1,

        "clinical_observation_count":
            len(result.final_state.clinical_relevant.observations)
            == expected_observations,

        "outbound_state_unchanged":
            result.steps[0].state_before
            == result.steps[0].state_after
            and result.steps[3].state_before
            == result.steps[3].state_after,

        "adaptive_activity_selection":
            result.steps[0].candidate is not None
            and result.steps[3].candidate is not None
            and result.steps[0].candidate.activity.activity_id
            == f"{result.plan.domain_id}-EDU-001"
            and result.steps[3].candidate.activity.activity_id
            == f"{result.plan.domain_id}-QUIZ-001",
    }

    executions = ExecutionStore(connection)

    checks["persisted_execution_and_audit"] = all(
        step.execution is not None
        and step.execution.persisted
        and executions.get(
            step.execution.record.execution_id
        ) == step.execution.record

        for step in result.steps
    )

    return checks


def main():

    manifest, bundle = validate_fixture_dataset(
        ROOT,
        DATASET,
    )

    now = datetime.fromisoformat(
        manifest["simulation_time"]
    )

    runtime = ROOT / "runtime"

    runtime.mkdir(exist_ok=True)

    output = Path(
        tempfile.mkdtemp(
            prefix="prototype-demo-",
            dir=runtime,
        )
    )

    dataset_hash = sha256_file(
        DATASET / "manifest.json"
    )

    summaries = []

    print("===== SA-DTAG FORMATIVE PROTOTYPE DEMONSTRATION =====")
    print("Purpose: FORMATIVE_DEVELOPMENT")
    print("Simulation time:", now.isoformat())
    print("Output directory:", output)

    for domain in ("UC01", "UC02"):

        for scenario in (
            "NOMINAL",
            "INVALID_VERIFICATION",
        ):

            plan = None

            for variant in ExperimentalVariant:

                name = (
                    f"{domain}-{scenario}-{variant.value}"
                )

                database_path = output / f"{name}.sqlite3"

                trace_path = output / f"{name}.json"

                connection = connect_database(
                    database_path
                )

                try:

                    initialize_schema(connection)

                    seed_registry_fixtures(
                        connection,
                        ROOT,
                        DATASET,
                    )

                    seed_initial_states(
                        connection,
                        ROOT,
                        DATASET,
                    )

                    if scenario == "INVALID_VERIFICATION":

                        registry = RegistryStore(
                            connection
                        ).verification

                        previous = registry.get_latest(
                            f"{domain}-P001-VER-001"
                        )

                        registry.append(
                            previous.model_copy(
                                update={
                                    "record_version":
                                        previous.record_version + 1,

                                    "status":
                                        VerificationStatus.INVALID,
                                }
                            )
                        )

                    if plan is None:

                        plan = make_plan(
                            connection,
                            bundle,
                            domain,
                            scenario,
                            now,
                        )

                    result = ClosedLoopSimulator(
                        connection,
                        policy_provider,
                        configuration_provider,
                    ).run(
                        plan,
                        variant,
                    )

                    write_json(
                        trace_path,
                        result.model_dump(mode="json"),
                    )

                    checks = verify_trace(
                        connection,
                        result,
                        scenario,
                    )

                    row = {
                        "domain": domain,
                        "scenario": scenario,
                        "variant": variant.value,

                        "plan_sha256":
                            result.plan_sha256,

                        "trace_sha256":
                            contract_digest(result),

                        "trace_file_sha256":
                            sha256_file(trace_path),

                        "trace_file":
                            trace_path.name,

                        "database_file":
                            database_path.name,

                        "initial_state_sha256":
                            contract_digest(result.initial_state),

                        "final_state_version":
                            result.final_state.state_version,

                        "engagement_points":
                            result.final_state.engagement.engagement_points,

                        "observations":
                            len(
                                result.final_state
                                .clinical_relevant.observations
                            ),

                        "checks": checks,

                        "verified":
                            all(checks.values()),
                    }

                    summaries.append(row)

                    print(f"\n===== {name} =====")

                    for step in result.steps:

                        decision = (
                            step.decision.outcome.value

                            if step.decision is not None
                            else "NONE"
                        )

                        execution = (
                            step.execution.record.status.value

                            if step.execution is not None
                            else "NONE"
                        )

                        print(
                            f"{step.step_id} "
                            f"{step.kind:8} "
                            f"{decision:18} "
                            f"{execution:12} "
                            f"state={step.state_after.state_version}"
                        )

                    print(
                        "Final points:",
                        row["engagement_points"],
                    )

                    print(
                        "Final observations:",
                        row["observations"],
                    )

                    print(
                        "Formative checks:",
                        "PASSED" if row["verified"] else "FAILED",
                    )

                finally:

                    connection.close()

    comparison_checks = []

    for domain in ("UC01", "UC02"):

        for scenario in (
            "NOMINAL",
            "INVALID_VERIFICATION",
        ):

            pair = [
                row
                for row in summaries

                if row["domain"] == domain
                and row["scenario"] == scenario
            ]

            comparison_checks.append({
                "domain": domain,
                "scenario": scenario,

                "identical_plan":
                    len({r["plan_sha256"] for r in pair}) == 1,

                "identical_initial_state":
                    len({
                        r["initial_state_sha256"]
                        for r in pair
                    }) == 1,
            })

    validate_fixture_dataset(ROOT, DATASET)

    dataset_unchanged = (
        sha256_file(DATASET / "manifest.json")
        == dataset_hash
    )

    verified = (
        len(summaries) == 8

        and all(
            row["verified"]
            for row in summaries
        )

        and all(
            item["identical_plan"]
            and item["identical_initial_state"]

            for item in comparison_checks
        )

        and dataset_unchanged
    )

    summary = {
        "purpose": "FORMATIVE_PROTOTYPE_DEMONSTRATION",

        "contains_summative_results": False,

        "dataset_id": manifest["dataset_id"],

        "dataset_manifest_sha256": dataset_hash,

        "dataset_integrity_preserved": dataset_unchanged,

        "simulation_time": now.isoformat(),

        "python_version": sys.version,

        "sqlite_version": sqlite3.sqlite_version,

        "git_head": subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            text=True,
        ).strip(),

        "policy_set_sha256": {
            variant.value: contract_digest(
                load_policy_set(ROOT, variant)
            )

            for variant in ExperimentalVariant
        },

        "comparative_controls": comparison_checks,

        "runs": summaries,

        "verified": verified,
    }

    write_json(
        output / "summary.json",
        summary,
    )

    print("\n===== DEMONSTRATION SUMMARY =====")

    print(
        f"{'DOMAIN':8} {'SCENARIO':23} {'VARIANT':8} "
        f"{'STATE':6} {'POINTS':7} {'OBS':5} RESULT"
    )

    for row in summaries:

        print(
            f"{row['domain']:8} "
            f"{row['scenario']:23} "
            f"{row['variant']:8} "
            f"{row['final_state_version']:<6} "
            f"{row['engagement_points']:<7} "
            f"{row['observations']:<5} "
            f"{'PASS' if row['verified'] else 'FAIL'}"
        )

    print("\nIndependent simulation runs:", len(summaries))

    print(
        "Dataset integrity:",
        "PASSED" if dataset_unchanged else "FAILED",
    )

    print("Output directory:", output)

    print(
        "\nPROTOTYPE DEMONSTRATION "
        + ("SUCCESSFUL" if verified else "FAILED")
    )

    return 0 if verified else 1


if __name__ == "__main__":

    raise SystemExit(main())
