"""CLI entrypoint for SA-DTAG experimental evaluation and M08 timing (04.06.07 Step 4)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from sa_dtag.simulation.experimental_evaluation import (
    EvaluationReport,
    MetricBounds,
    evaluate_batch_run,
    write_evaluation_report,
)
from sa_dtag.simulation.experimental_harness import (
    DRAFT_EXPERIMENTAL_MANIFEST_SHA256,
    ExperimentalHarnessError,
)
from sa_dtag.simulation.experimental_runner import RunPurpose
from sa_dtag.simulation.experimental_timing import (
    DEFAULT_MEASURED_REPS,
    DEFAULT_TIMING_DOMAINS,
    DEFAULT_TIMING_SCENARIOS,
    DEFAULT_WARMUP_REPS,
    TimingReport,
    run_timing_benchmark,
    write_timing_report,
)


ROOT = Path(__file__).resolve().parents[1]


def _parse_multi_values(raw_values: list[str] | None, label: str) -> tuple[str, ...] | None:
    if raw_values is None:
        return None
    parsed: list[str] = []
    for entry in raw_values:
        for part in entry.split(","):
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


def _fmt_bounds(bounds: MetricBounds) -> str:
    if bounds.denominator == 0:
        return "N/A (0/0)"
    rate = "None" if bounds.rate is None else f"{bounds.rate:.4f}"
    return (
        f"{bounds.numerator}/{bounds.denominator} "
        f"(indet={bounds.indeterminate}, rate={rate}, "
        f"bounds=[{bounds.lower_bound:.4f}, {bounds.upper_bound:.4f}])"
    )


def _fmt_ms(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.3f}"


def _integrity_error_totals(report: EvaluationReport) -> dict[str, int]:
    fk = sum(len(d.foreign_key_violations) for d in report.database_integrity)
    digest = sum(len(d.digest_mismatches) for d in report.database_integrity)
    schema = sum(len(d.schema_errors) for d in report.database_integrity)
    binding = sum(len(d.binding_errors) for d in report.database_integrity)
    return {
        "foreign_key_violations": fk,
        "digest_mismatches": digest,
        "schema_errors": schema,
        "binding_errors": binding,
        "total": fk + digest + schema + binding,
    }


def _print_evaluation_summary(report: EvaluationReport, report_path: Path) -> None:
    errs = _integrity_error_totals(report)
    print("===== EXPERIMENTAL EVALUATION SUMMARY =====")
    print("Run ID:", report.run_id)
    print("Report path:", report_path)
    print("Purpose:", report.purpose.value)
    print("Manifest status:", report.manifest_status)
    print("Oracle status:", report.oracle_status)
    print("Summative freeze:", report.summative_freeze)
    print("contains_summative_results:", report.contains_summative_results)
    print(
        f"Cells: scheduled={report.scheduled_cell_count}, "
        f"evaluated={report.evaluated_cell_count}, "
        f"failed={report.failed_cell_count}, "
        f"aborted_early={report.aborted_early}"
    )
    print(
        f"Databases: intact={report.intact_database_count}, "
        f"corrupted={report.corrupted_database_count}"
    )
    print(
        f"Integrity errors: fk={errs['foreign_key_violations']}, "
        f"digest={errs['digest_mismatches']}, "
        f"schema={errs['schema_errors']}, "
        f"binding={errs['binding_errors']}, "
        f"total={errs['total']}"
    )
    print(
        f"Focal observations: {len(report.steps)} "
        f"(fresh-decision-eligible={sum(s.fresh_decision_eligible for s in report.steps)})"
    )
    for variant in ("B1", "P1"):
        st = report.by_variant[variant]
        if st.step_count == 0:
            continue
        print(f"\n[{variant}] steps={st.step_count}")
        print("  M01 decision conformance:", _fmt_bounds(st.m01.bounds))
        print(
            f"  M02 execution conformance: combined={_fmt_bounds(st.m02.combined)}, "
            f"exec={_fmt_bounds(st.m02.execution_only)}, eff={_fmt_bounds(st.m02.state_effect_only)}"
        )
        print(
            f"  M03 invalid admission: {_fmt_bounds(st.m03.admission_bounds)} "
            f"(b1_gap={st.m03.b1_oracle_conforming_gap_admissions}, non_gap={st.m03.non_gap_admissions})"
        )
        print("  M04 valid acceptance:", _fmt_bounds(st.m04.acceptance_bounds))
        print(
            f"  M05 unresolved handling: {_fmt_bounds(st.m05.handling_bounds)}, "
            f"adm={_fmt_bounds(st.m05.admission_bounds)} "
            f"(b1_gap={st.m05.b1_oracle_conforming_gap_admissions})"
        )
        print("  M06 invariant violations:", _fmt_bounds(st.m06.overall_bounds))
        print("  M07 traceability completeness:", _fmt_bounds(st.m07.trace_chain_bounds))
    print("\nM09 cross-domain equivalence:", _fmt_bounds(report.m09.equivalence_bounds))
    if report.m09.provenance_config_mismatches:
        print("M09 provenance config mismatches:", report.m09.provenance_config_mismatches)


def _print_timing_summary(report: TimingReport, report_path: Path) -> None:
    print("===== M08 TIMING BENCHMARK SUMMARY =====")
    print("Report path:", report_path)
    print("Purpose:", report.purpose.value)
    print("Manifest status:", report.manifest_status)
    print("Summative freeze:", report.summative_freeze)
    print("contains_summative_results:", report.contains_summative_results)
    print(f"Clock: {report.clock_source} (alternating B1/P1={report.alternating_order})")
    print(
        f"Runs: scenarios={','.join(report.scenarios)}, "
        f"domains={','.join(report.domains)}, "
        f"warmup={report.warmup_reps}, measured={report.measured_reps}, "
        f"total_measured={report.actual_measured_runs}/{report.planned_measured_runs}"
    )
    print("\nPaired decision-registration overhead (P1 - B1):")
    for pair in report.paired_summaries:
        rel = (
            "N/A"
            if pair.decision_relative_overhead_pct is None
            else f"{pair.decision_relative_overhead_pct:+.2f}%"
        )
        diff_med = _fmt_ms(pair.decision_paired_diff_ms.median_ms)
        print(
            f"  {pair.scenario_id}-{pair.domain_id} (n={pair.measured_pairs}): "
            f"B1_med={_fmt_ms(pair.decision_b1_median_ms)} ms, "
            f"P1_med={_fmt_ms(pair.decision_p1_median_ms)} ms, "
            f"diff_med={diff_med} ms, rel={rel}"
        )
    if report.discrepancies:
        print("\nDiscrepancies / notes:")
        for note in report.discrepancies:
            print(f"  - {note}")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate verified SA-DTAG batch run directories (M01-M07, M09) "
            "and/or run the M08 processing-overhead timing benchmark without "
            "mutating repository files or overwriting existing output directories."
        )
    )

    parser.add_argument(
        "--repo-root",
        type=Path,
        default=ROOT,
        help="Repository root directory (defaults to this repository).",
    )
    parser.add_argument(
        "--run-dir",
        type=Path,
        default=None,
        help="Existing persisted batch run directory (<run-root>/<run-id>) to evaluate.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Fresh non-protected directory to receive evaluation_report.json.",
    )
    parser.add_argument(
        "--oracle-path",
        type=Path,
        default=None,
        help="Optional override path to SUMMATIVE_ORACLE_DRAFT.md.",
    )
    parser.add_argument(
        "--inventory-path",
        type=Path,
        default=None,
        help="Optional override path to SUMMATIVE_SCENARIO_INVENTORY_DRAFT.md.",
    )
    parser.add_argument(
        "--expected-manifest-sha256",
        default=DRAFT_EXPERIMENTAL_MANIFEST_SHA256,
        help="Expected SHA-256 digest of the experimental fixture manifest.",
    )

    # M08 timing options
    parser.add_argument(
        "--run-timing",
        action="store_true",
        help="Execute the M08 processing-overhead timing benchmark.",
    )
    parser.add_argument(
        "--timing-output-dir",
        type=Path,
        default=None,
        help="Fresh non-protected directory to receive timing_report.json.",
    )
    parser.add_argument(
        "--timing-scenario",
        action="append",
        default=None,
        help=(
            "Timing scenario ID filter (repeatable or comma-separated; "
            f"defaults to {','.join(DEFAULT_TIMING_SCENARIOS)})."
        ),
    )
    parser.add_argument(
        "--timing-domain",
        action="append",
        default=None,
        help=(
            "Timing domain ID filter (repeatable or comma-separated; "
            f"defaults to {','.join(DEFAULT_TIMING_DOMAINS)})."
        ),
    )
    parser.add_argument(
        "--warmup-reps",
        type=int,
        default=DEFAULT_WARMUP_REPS,
        help=f"Warm-up repetitions per cell (default: {DEFAULT_WARMUP_REPS}).",
    )
    parser.add_argument(
        "--measured-reps",
        type=int,
        default=DEFAULT_MEASURED_REPS,
        help=f"Measured repetitions per cell (default: {DEFAULT_MEASURED_REPS}).",
    )
    parser.add_argument(
        "--skip-workflow-timing",
        action="store_true",
        help="Skip secondary full-workflow timing and measure decision registration only.",
    )
    parser.add_argument(
        "--timing-purpose",
        choices=[item.value for item in RunPurpose],
        default=RunPurpose.VERIFICATION.value,
        help="Provenance label for timing benchmark (defaults to VERIFICATION).",
    )

    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Emit structured JSON summary to stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        do_eval = args.run_dir is not None or args.output_dir is not None
        do_timing = args.run_timing or args.timing_output_dir is not None

        if not do_eval and not do_timing:
            raise ExperimentalHarnessError(
                "Specify --run-dir/--output-dir for evaluation, "
                "--run-timing/--timing-output-dir for M08 timing, or both."
            )

        if do_eval and (args.run_dir is None or args.output_dir is None):
            raise ExperimentalHarnessError(
                "Both --run-dir and --output-dir are required for evaluation."
            )

        if do_timing and (not args.run_timing or args.timing_output_dir is None):
            raise ExperimentalHarnessError(
                "Both --run-timing and --timing-output-dir are required for M08 timing."
            )

        json_payload: dict[str, object] = {
            "contains_summative_results": False,
        }
        exit_code = 0

        if do_eval:
            eval_report = evaluate_batch_run(
                args.run_dir,
                args.repo_root,
                oracle_path=args.oracle_path,
                inventory_path=args.inventory_path,
                expected_experimental_sha256=args.expected_manifest_sha256,
            )
            eval_path = write_evaluation_report(
                eval_report,
                args.output_dir,
                repo_root=args.repo_root,
                run_dir=args.run_dir,
            )
            errs = _integrity_error_totals(eval_report)
            if (
                errs["total"] > 0
                or eval_report.corrupted_database_count > 0
                or eval_report.failed_cell_count > 0
            ):
                exit_code = 1

            if args.json_output:
                json_payload["evaluation"] = {
                    "run_id": eval_report.run_id,
                    "report_path": str(eval_path),
                    "contains_summative_results": eval_report.contains_summative_results,
                    "scheduled_cell_count": eval_report.scheduled_cell_count,
                    "evaluated_cell_count": eval_report.evaluated_cell_count,
                    "failed_cell_count": eval_report.failed_cell_count,
                    "intact_database_count": eval_report.intact_database_count,
                    "corrupted_database_count": eval_report.corrupted_database_count,
                    "focal_observation_count": len(eval_report.steps),
                    "integrity_errors": errs,
                }
            else:
                _print_evaluation_summary(eval_report, eval_path)

        if do_timing:
            timing_report = run_timing_benchmark(
                args.repo_root,
                scenarios=_parse_multi_values(args.timing_scenario, "timing-scenario"),
                domains=_parse_multi_values(args.timing_domain, "timing-domain"),
                warmup_reps=args.warmup_reps,
                measured_reps=args.measured_reps,
                include_workflow_timing=not args.skip_workflow_timing,
                purpose=RunPurpose(args.timing_purpose),
                expected_manifest_sha256=args.expected_manifest_sha256,
            )
            timing_path = write_timing_report(
                timing_report,
                args.timing_output_dir,
                repo_root=args.repo_root,
            )
            if args.json_output:
                json_payload["timing"] = {
                    "report_path": str(timing_path),
                    "contains_summative_results": timing_report.contains_summative_results,
                    "scenarios": list(timing_report.scenarios),
                    "domains": list(timing_report.domains),
                    "warmup_reps": timing_report.warmup_reps,
                    "measured_reps": timing_report.measured_reps,
                    "actual_measured_runs": timing_report.actual_measured_runs,
                    "planned_measured_runs": timing_report.planned_measured_runs,
                    "discrepancy_count": len(timing_report.discrepancies),
                }
            else:
                if do_eval:
                    print()
                _print_timing_summary(timing_report, timing_path)

        if args.json_output:
            _print_json(json_payload)

        return exit_code

    except ExperimentalHarnessError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
