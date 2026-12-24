"""CLI entrypoint for deterministic SA-DTAG experimental runs (04.06.06.08)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from sa_dtag.simulation.experimental_harness import (
    DRAFT_EXPERIMENTAL_MANIFEST_SHA256,
    ExperimentalHarnessError,
)
from sa_dtag.simulation.experimental_runner import (
    RunPurpose,
    execute_batch,
    plan_batch,
    verify_batch_run,
)


ROOT = Path(__file__).resolve().parents[1]


def _parse_multi_values(raw_values: list[str] | None, label: str) -> tuple[str, ...] | None:
    if raw_values is None:
        return None
    parsed: list[str] = []
    for entry in raw_values:
        parts = entry.split(",")
        for part in parts:
            cleaned = part.strip()
            if not cleaned:
                raise ExperimentalHarnessError(
                    f"Empty token in --{label} filter: {entry!r}"
                )
            parsed.append(cleaned)
    if not parsed:
        raise ExperimentalHarnessError(f"Filter --{label} must not be empty.")
    return tuple(parsed)


def _print_json(payload: dict) -> None:
    print(
        json.dumps(
            payload,
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Plan, execute, or verify deterministic SA-DTAG experimental "
            "schedules without oracle evaluation or silent overwrites."
        )
    )

    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate schedule and route coverage without creating files or databases.",
    )
    mode_group.add_argument(
        "--verify-run",
        type=Path,
        default=None,
        metavar="RUN_DIR",
        help="Verify persisted manifests and cell database SHA-256 digests read-only.",
    )

    parser.add_argument(
        "--run-root",
        type=Path,
        default=None,
        help="Parent directory for fresh isolated run output (<run-root>/<run-id>).",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=ROOT,
        help="Repository root directory (defaults to this repository).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Optional override path for the experimental fixture manifest JSON.",
    )
    parser.add_argument(
        "--expected-manifest-sha256",
        default=DRAFT_EXPERIMENTAL_MANIFEST_SHA256,
        help="Expected SHA-256 digest of the experimental fixture manifest.",
    )
    parser.add_argument(
        "--purpose",
        choices=[item.value for item in RunPurpose],
        default=None,
        help="Provenance label for executed runs (defaults to VERIFICATION).",
    )
    parser.add_argument(
        "--fail-fast",
        action="store_true",
        help="Stop launching remaining cells after the first unexpected cell failure.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Emit structured JSON output to stdout.",
    )

    parser.add_argument(
        "--family",
        action="append",
        default=None,
        help="Scenario family filter (repeatable or comma-separated).",
    )
    parser.add_argument(
        "--scenario",
        action="append",
        default=None,
        help="Scenario ID filter (repeatable or comma-separated).",
    )
    parser.add_argument(
        "--domain",
        action="append",
        default=None,
        help="Domain ID filter: UC01, UC02 (repeatable or comma-separated).",
    )
    parser.add_argument(
        "--variant",
        action="append",
        default=None,
        help="Policy variant filter: B1, P1 (repeatable or comma-separated).",
    )
    parser.add_argument(
        "--mode",
        action="append",
        default=None,
        help="Execution mode filter: ISOLATED, CLOSED_LOOP (repeatable or comma-separated).",
    )
    parser.add_argument(
        "--route",
        action="append",
        default=None,
        help="Experimental route filter (repeatable or comma-separated).",
    )
    parser.add_argument(
        "--registration-phase",
        action="append",
        default=None,
        help="Registration phase filter (repeatable or comma-separated).",
    )

    return parser


def _print_counts(label: str, counts: dict[str, int]) -> None:
    rendered = ", ".join(f"{key}={value}" for key, value in counts.items())
    print(f"{label}: {rendered}")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.verify_run is not None:
            incompatible = any(
                value is not None and value is not False
                for value in (
                    args.run_root,
                    args.manifest,
                    args.purpose,
                    args.fail_fast,
                    args.family,
                    args.scenario,
                    args.domain,
                    args.variant,
                    args.mode,
                    args.route,
                    args.registration_phase,
                )
            )
            if incompatible:
                raise ExperimentalHarnessError(
                    "--verify-run cannot be combined with execution or selection flags."
                )

            summary = verify_batch_run(args.verify_run)
            if args.json_output:
                _print_json(summary.model_dump(mode="json"))
            else:
                print("===== EXPERIMENTAL RUN VERIFICATION =====")
                print("Run ID:", summary.run_id)
                print("Run dir:", summary.run_dir)
                print("Schedule SHA-256:", summary.schedule_sha256)
                print("Outcomes SHA-256:", summary.outcomes_sha256)
                print("Run manifest SHA-256:", summary.run_manifest_sha256)
                print(
                    f"Cells: scheduled={summary.scheduled_count}, "
                    f"executed={summary.executed_count}, "
                    f"failed={summary.failed_count}, "
                    f"aborted_early={summary.aborted_early}"
                )
                print("Verified cell DBs:", summary.verified_database_count)
                print("Manifest status:", summary.manifest_status)
                print("Summative freeze:", summary.summative_freeze)
                print("\nRUN ARTIFACT INTEGRITY VERIFIED")
            return 0

        if not args.dry_run and args.run_root is None:
            raise ExperimentalHarnessError(
                "--run-root is required unless --dry-run or --verify-run is specified."
            )

        if args.dry_run and args.fail_fast:
            raise ExperimentalHarnessError("--fail-fast cannot be combined with --dry-run.")

        if args.dry_run and args.purpose is not None:
            raise ExperimentalHarnessError("--purpose cannot be combined with --dry-run.")

        planned = plan_batch(
            args.repo_root,
            manifest_path=args.manifest,
            expected_manifest_sha256=args.expected_manifest_sha256,
            families=_parse_multi_values(args.family, "family"),
            scenario_ids=_parse_multi_values(args.scenario, "scenario"),
            domain_ids=_parse_multi_values(args.domain, "domain"),
            variants=_parse_multi_values(args.variant, "variant"),
            modes=_parse_multi_values(args.mode, "mode"),
            routes=_parse_multi_values(args.route, "route"),
            registration_phases=_parse_multi_values(
                args.registration_phase,
                "registration-phase",
            ),
            run_root=args.run_root,
        )

        if args.dry_run:
            summary = planned.summary
            if args.json_output:
                _print_json(summary.model_dump(mode="json"))
            else:
                print("===== EXPERIMENTAL BATCH DRY RUN =====")
                print("Run ID:", summary.run_id)
                print("Schedule SHA-256:", summary.schedule_sha256)
                print("Scheduled cells:", summary.scheduled_count)
                _print_counts("Families", summary.family_counts)
                _print_counts("Domains", summary.domain_counts)
                _print_counts("Variants", summary.variant_counts)
                _print_counts("Modes", summary.mode_counts)
                _print_counts("Routes", summary.route_counts)
                print("Manifest status:", summary.manifest_status)
                print("Summative freeze:", summary.summative_freeze)
                print("\nDRY RUN VERIFIED (NO FILES CREATED)")
            return 0

        purpose = (
            RunPurpose(args.purpose)
            if args.purpose is not None
            else RunPurpose.VERIFICATION
        )
        result = execute_batch(
            planned.catalogue,
            planned.run_spec,
            run_root=args.run_root,
            purpose=purpose,
            fail_fast=args.fail_fast,
        )
        manifest = result.manifest
        if args.json_output:
            _print_json({
                "run_id": manifest.run_id,
                "run_dir": str(result.run_dir),
                "run_manifest_path": str(result.run_manifest_path),
                "provenance_path": str(result.provenance_path),
                "schedule_sha256": manifest.schedule_sha256,
                "outcomes_sha256": manifest.outcomes_sha256,
                "scheduled_count": manifest.scheduled_count,
                "executed_count": manifest.executed_count,
                "failed_count": manifest.failed_count,
                "aborted_early": manifest.aborted_early,
                "isolated_cell_count": manifest.isolated_cell_count,
                "closed_loop_cell_count": manifest.closed_loop_cell_count,
                "closed_loop_step_count": manifest.closed_loop_step_count,
                "observed_phase_count": manifest.observed_phase_count,
                "purpose": result.provenance.purpose.value,
                "manifest_status": result.provenance.manifest_status,
                "summative_freeze": result.provenance.summative_freeze,
            })
        else:
            print("===== EXPERIMENTAL BATCH EXECUTION =====")
            print("Run ID:", manifest.run_id)
            print("Run dir:", result.run_dir)
            print("Schedule SHA-256:", manifest.schedule_sha256)
            print("Outcomes SHA-256:", manifest.outcomes_sha256)
            print(
                f"Cells: scheduled={manifest.scheduled_count}, "
                f"executed={manifest.executed_count}, "
                f"failed={manifest.failed_count}, "
                f"aborted_early={manifest.aborted_early}"
            )
            print(
                f"Observations: isolated={manifest.isolated_cell_count}, "
                f"closed_loop_cells={manifest.closed_loop_cell_count}, "
                f"closed_loop_steps={manifest.closed_loop_step_count}"
            )
            print("Purpose:", result.provenance.purpose.value)
            print("Manifest status:", result.provenance.manifest_status)
            print("Summative freeze:", result.provenance.summative_freeze)
            if manifest.failed_count == 0 and not manifest.aborted_early:
                print("\nBATCH EXECUTION COMPLETE (ORACLE EVALUATION NOT PERFORMED)")
            else:
                print("\nBATCH EXECUTION COMPLETED WITH FAILURES", file=sys.stderr)

        return 0 if (manifest.failed_count == 0 and not manifest.aborted_early) else 1

    except ExperimentalHarnessError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
