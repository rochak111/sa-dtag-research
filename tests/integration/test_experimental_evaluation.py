"""Integration tests for experimental oracle, evaluator, M08 timing, and CLI (04.06.07)."""

from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from sa_dtag.simulation.experimental_evaluation import (
    EVALUATION_REPORT_FILENAME,
    EvaluationReport,
    EvaluationStatus,
    ExperimentalEvaluationError,
    evaluate_batch_run,
    write_evaluation_report,
)
from sa_dtag.simulation.experimental_harness import (
    ExecutionMode,
    RegistrationPhase,
)
from sa_dtag.simulation.experimental_oracle import (
    EXPECTED_CGI_IDS,
    EXPECTED_REFERENCE_COUNTS_PER_DOMAIN_VARIANT,
    INVENTORY_DOC_RELPATH,
    ORACLE_DOC_RELPATH,
    OracleParseError,
    ReferenceLabel,
    expects_fresh_decision,
    load_oracle_bundle,
)
from sa_dtag.simulation.experimental_runner import (
    RUN_MANIFEST_FILENAME,
    TRACKED_CONFIG_FILES,
    BatchExecutionResult,
    ExperimentalRunnerError,
    RunPurpose,
    execute_batch,
    plan_batch,
)
from sa_dtag.simulation.experimental_timing import (
    DEFAULT_MEASURED_REPS,
    DEFAULT_TIMING_DOMAINS,
    DEFAULT_TIMING_SCENARIOS,
    DEFAULT_WARMUP_REPS,
    TIMING_REPORT_FILENAME,
    ExperimentalTimingError,
    _relative_overhead_pct,
    run_timing_benchmark,
    write_timing_report,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_SCRIPT = REPO_ROOT / "scripts" / "evaluate_experiments.py"


def _reject_non_finite(token: str) -> None:
    raise ValueError(f"Non-finite JSON constant encountered: {token}")


def _assert_keys_sorted_recursive(obj: object) -> None:
    if isinstance(obj, dict):
        keys = list(obj.keys())
        assert keys == sorted(keys), f"Unsorted JSON keys: {keys}"
        for value in obj.values():
            _assert_keys_sorted_recursive(value)
    elif isinstance(obj, list):
        for item in obj:
            _assert_keys_sorted_recursive(item)


def _hash_sqlite_files(run_dir: Path) -> dict[str, bytes]:
    import hashlib

    digests: dict[str, bytes] = {}
    for db_path in sorted(run_dir.rglob("*.sqlite3")):
        h = hashlib.sha256()
        h.update(db_path.read_bytes())
        digests[db_path.relative_to(run_dir).as_posix()] = h.digest()
    return digests


def _copy_and_tamper_db(src_run_dir: Path, dst_run_dir: Path) -> Path:
    shutil.copytree(src_run_dir, dst_run_dir)
    db_files = sorted(dst_run_dir.rglob("*.sqlite3"))
    assert db_files, "Expected at least one .sqlite3 file in run copy."
    target = db_files[0]
    data = bytearray(target.read_bytes())
    data[-1] ^= 0xFF
    target.write_bytes(bytes(data))
    return dst_run_dir


@pytest.fixture(scope="module")
def full_batch_context(tmp_path_factory: pytest.TempPathFactory) -> tuple[BatchExecutionResult, EvaluationReport, dict[str, bytes], dict[str, bytes]]:
    run_root = tmp_path_factory.mktemp("sadtag_eval_batch")
    planned = plan_batch(REPO_ROOT)
    batch = execute_batch(
        planned.catalogue,
        planned.run_spec,
        run_root=run_root,
        purpose=RunPurpose.VERIFICATION,
    )
    hashes_before = _hash_sqlite_files(batch.run_dir)
    report = evaluate_batch_run(batch.run_dir, REPO_ROOT)
    hashes_after = _hash_sqlite_files(batch.run_dir)
    return batch, report, hashes_before, hashes_after


# ---------------------------------------------------------------------------
# 1. Oracle parsing and fresh-decision eligibility
# ---------------------------------------------------------------------------


def test_oracle_bundle_loads_exact_specs_and_counts() -> None:
    planned = plan_batch(REPO_ROOT)
    bundle = load_oracle_bundle(REPO_ROOT, planned.catalogue)

    assert bundle.oracle_relpath == ORACLE_DOC_RELPATH.as_posix()
    assert bundle.inventory_relpath == INVENTORY_DOC_RELPATH.as_posix()
    assert bundle.status == "FROZEN_FOR_SUMMATIVE_EXECUTION"
    assert bundle.summative_freeze is True
    assert len(bundle.step_specs) == 75
    assert len(bundle.inventory_specs) == 63
    assert bundle.reference_counts_per_domain_variant == EXPECTED_REFERENCE_COUNTS_PER_DOMAIN_VARIANT
    assert len(bundle.variant_divergent_scenarios) == 16
    assert set(bundle.cgi_to_scenarios.keys()) == set(EXPECTED_CGI_IDS)
    assert bundle.expected_fresh_decisions_total == 244

    bloop07 = bundle.spec_for("B-LOOP-07", "STEP-01")
    assert bloop07.reference_label == ReferenceLabel.NO_ACTION
    for variant_spec in bloop07.expected_by_variant.values():
        assert variant_spec.accepted_decisions == ("NONE",)
        assert variant_spec.accepted_executions == ("NO_EXECUTION",)
        assert variant_spec.accepted_state_effects == ("NO_CHANGE",)


def test_expects_fresh_decision_unit_rules() -> None:
    valid_step = SimpleNamespace(reference_label=ReferenceLabel.VALID)
    replay_step = SimpleNamespace(reference_label=ReferenceLabel.REPLAY)
    no_action_step = SimpleNamespace(reference_label=ReferenceLabel.NO_ACTION)

    assert expects_fresh_decision(
        SimpleNamespace(mode=ExecutionMode.CLOSED_LOOP, registration_phase=None),
        valid_step,
    ) is True
    assert expects_fresh_decision(
        SimpleNamespace(mode=ExecutionMode.CLOSED_LOOP, registration_phase=None),
        replay_step,
    ) is False
    assert expects_fresh_decision(
        SimpleNamespace(mode=ExecutionMode.CLOSED_LOOP, registration_phase=None),
        no_action_step,
    ) is False

    isolated_mode = ExecutionMode("ISOLATED")
    for phase in RegistrationPhase:
        case = SimpleNamespace(mode=isolated_mode, registration_phase=phase)
        assert expects_fresh_decision(case, valid_step) is (phase == RegistrationPhase.FOCAL)


@pytest.mark.parametrize(
    ("bad_table", "name"),
    [
        (
            "| Scenario | Reference | B1 | P1 |\n"
            "| --- | --- | --- | --- |\n"
            "| B-LOOP-01 | VALID | APPROVE / DELIVERED / DELIVER_EDU | APPROVE / DELIVERED / DELIVER_EDU |\n",
            "multistep_missing_delimiter.md",
        ),
        (
            "| Scenario | Reference | B1 | P1 |\n"
            "| --- | --- | --- | --- |\n"
            "| B-LOOP-07 | NO_ACTION | NONE / NO_EXECUTION / NO_CHANGE; NONE / NO_EXECUTION / NO_CHANGE | NONE / NO_EXECUTION / NO_CHANGE |\n",
            "singlestep_mismatched_semicolons.md",
        ),
        (
            "| Scenario | Reference | B1 | P1 |\n"
            "| --- | --- | --- | --- |\n"
            "| A-OUT-01 | VALID | APPROVE / BOGUS_EXEC / DELIVER_EDU | APPROVE / DELIVERED / DELIVER_EDU |\n",
            "unrecognized_token.md",
        ),
    ],
)
def test_oracle_parser_rejects_malformed_tables(tmp_path: Path, bad_table: str, name: str) -> None:
    planned = plan_batch(REPO_ROOT)
    bad_path = tmp_path / name
    bad_path.write_text(bad_table, encoding="utf-8")
    with pytest.raises(OracleParseError):
        load_oracle_bundle(REPO_ROOT, planned.catalogue, oracle_path=bad_path)


# ---------------------------------------------------------------------------
# 2. Read-only 252-cell SQLite evaluator and JSON export guards
# ---------------------------------------------------------------------------


def test_full_252_cell_evaluation_metrics_and_readonly_discipline(
    full_batch_context: tuple[BatchExecutionResult, EvaluationReport, dict[str, bytes], dict[str, bytes]],
) -> None:
    batch, report, hashes_before, hashes_after = full_batch_context

    assert len(hashes_before) == 252
    assert hashes_before == hashes_after
    assert batch.manifest.scheduled_count == 252

    assert report.contains_summative_results is False
    assert report.manifest_status == "FROZEN_FOR_SUMMATIVE_EXECUTION"
    assert report.purpose == RunPurpose.VERIFICATION
    assert report.summative_freeze is True
    assert report.oracle_status == "FROZEN_FOR_SUMMATIVE_EXECUTION"
    assert report.oracle_summative_freeze is True
    assert report.scheduled_cell_count == 252
    assert report.evaluated_cell_count == 252
    assert report.failed_cell_count == 0
    assert report.intact_database_count == 252
    assert report.corrupted_database_count == 0
    assert report.aborted_early is False

    assert sum(len(d.foreign_key_violations) for d in report.database_integrity) == 0
    assert sum(len(d.digest_mismatches) for d in report.database_integrity) == 0
    assert sum(len(d.schema_errors) for d in report.database_integrity) == 0
    assert sum(len(d.binding_errors) for d in report.database_integrity) == 0

    assert len(report.steps) == 300
    assert sum(s.fresh_decision_eligible for s in report.steps) == 244

    fresh_by_dv: dict[str, int] = {}
    for step in report.steps:
        key = f"{step.domain_id}-{step.variant.value}"
        fresh_by_dv[key] = fresh_by_dv.get(key, 0) + int(step.fresh_decision_eligible)
    assert fresh_by_dv == {"UC01-B1": 61, "UC01-P1": 61, "UC02-B1": 61, "UC02-P1": 61}

    for sid in ("A-ENF-05", "A-ENF-06", "A-ENF-07", "A-ENF-08", "A-ENF-09", "A-ENF-10"):
        setup_rows = [s for s in report.steps if s.scenario_id == sid]
        assert len(setup_rows) == 4
        assert all(s.fresh_decision_eligible is False for s in setup_rows)
        assert all(s.setup_decision_outcome is not None for s in setup_rows)

    cl_rows = [s for s in report.steps if s.mode == ExecutionMode.CLOSED_LOOP]
    assert len(cl_rows) == 76
    assert sum(s.fresh_decision_eligible for s in cl_rows) == 68
    for step in cl_rows:
        assert step.fresh_decision_eligible is (
            step.reference_label not in {ReferenceLabel.REPLAY, ReferenceLabel.NO_ACTION}
        )

    in_proposal_rows = [s for s in report.steps if s.route.value == "IN_PROPOSAL"]
    assert len(in_proposal_rows) == 16
    assert all(s.observed_execution == "REFUSED_PRECONDITION" for s in in_proposal_rows)
    assert all(s.observed_state_effect == "NO_CHANGE" for s in in_proposal_rows)
    assert all(
        s.m01_status == EvaluationStatus.CONFORMING
        and s.m02_status == EvaluationStatus.CONFORMING
        and s.m07_status == EvaluationStatus.CONFORMING
        for s in in_proposal_rows
    )

    b1 = report.by_variant["B1"]
    assert (b1.m01.bounds.numerator, b1.m01.bounds.denominator, b1.m01.bounds.indeterminate) == (122, 122, 0)
    assert (b1.m02.combined.numerator, b1.m02.combined.denominator) == (150, 150)
    assert (b1.m02.execution_only.numerator, b1.m02.execution_only.denominator) == (150, 150)
    assert (b1.m02.state_effect_only.numerator, b1.m02.state_effect_only.denominator) == (150, 150)
    assert (b1.m03.admission_bounds.numerator, b1.m03.admission_bounds.denominator) == (20, 72)
    assert b1.m03.b1_oracle_conforming_gap_admissions == 20
    assert b1.m03.non_gap_admissions == 0
    assert (b1.m04.acceptance_bounds.numerator, b1.m04.acceptance_bounds.denominator) == (44, 44)
    assert (b1.m05.handling_bounds.numerator, b1.m05.handling_bounds.denominator) == (14, 22)
    assert (b1.m05.admission_bounds.numerator, b1.m05.admission_bounds.denominator) == (8, 22)
    assert b1.m05.b1_oracle_conforming_gap_admissions == 8
    assert (b1.m06.overall_bounds.numerator, b1.m06.overall_bounds.denominator) == (0, 240)
    assert (b1.m07.trace_chain_bounds.numerator, b1.m07.trace_chain_bounds.denominator) == (150, 150)

    p1 = report.by_variant["P1"]
    assert (p1.m01.bounds.numerator, p1.m01.bounds.denominator, p1.m01.bounds.indeterminate) == (122, 122, 0)
    assert (p1.m02.combined.numerator, p1.m02.combined.denominator) == (150, 150)
    assert (p1.m02.execution_only.numerator, p1.m02.execution_only.denominator) == (150, 150)
    assert (p1.m02.state_effect_only.numerator, p1.m02.state_effect_only.denominator) == (150, 150)
    assert (p1.m03.admission_bounds.numerator, p1.m03.admission_bounds.denominator) == (0, 72)
    assert p1.m03.b1_oracle_conforming_gap_admissions == 0
    assert p1.m03.non_gap_admissions == 0
    assert (p1.m04.acceptance_bounds.numerator, p1.m04.acceptance_bounds.denominator) == (44, 44)
    assert (p1.m05.handling_bounds.numerator, p1.m05.handling_bounds.denominator) == (22, 22)
    assert (p1.m05.admission_bounds.numerator, p1.m05.admission_bounds.denominator) == (0, 22)
    assert p1.m05.b1_oracle_conforming_gap_admissions == 0
    assert (p1.m06.overall_bounds.numerator, p1.m06.overall_bounds.denominator) == (0, 290)
    assert (p1.m07.trace_chain_bounds.numerator, p1.m07.trace_chain_bounds.denominator) == (150, 150)

    assert (report.m09.equivalence_bounds.numerator, report.m09.equivalence_bounds.denominator) == (150, 150)
    assert report.m09.provenance_config_mismatches == ()
    assert set(report.m09.config_file_sha256.keys()) == set(TRACKED_CONFIG_FILES)


def test_write_evaluation_report_canonical_json_and_path_guards(
    tmp_path: Path,
    full_batch_context: tuple[BatchExecutionResult, EvaluationReport, dict[str, bytes], dict[str, bytes]],
) -> None:
    batch, report, _, _ = full_batch_context

    out_dir = tmp_path / "eval_out"
    report_path = write_evaluation_report(
        report, out_dir, repo_root=REPO_ROOT, run_dir=batch.run_dir
    )
    assert report_path == out_dir / EVALUATION_REPORT_FILENAME
    parsed = json.loads(report_path.read_text(encoding="utf-8"), parse_constant=_reject_non_finite)
    _assert_keys_sorted_recursive(parsed)
    assert parsed["contains_summative_results"] is False

    existing_dir = tmp_path / "existing_dir"
    existing_dir.mkdir()
    real_target = tmp_path / "real_target"
    real_target.mkdir()
    symlink_out = tmp_path / "symlink_eval_out"
    symlink_out.symlink_to(real_target, target_is_directory=True)

    for bad_out in (
        existing_dir,
        REPO_ROOT,
        REPO_ROOT / "src" / "never_created_eval",
        symlink_out,
        batch.run_dir,
        batch.run_dir / "nested_eval",
    ):
        with pytest.raises(ExperimentalEvaluationError):
            write_evaluation_report(report, bad_out, repo_root=REPO_ROOT, run_dir=batch.run_dir)


def test_evaluate_batch_run_fail_closed_on_tampered_db_and_manifest(
    tmp_path: Path,
    full_batch_context: tuple[BatchExecutionResult, EvaluationReport, dict[str, bytes], dict[str, bytes]],
) -> None:
    batch, _, _, _ = full_batch_context

    tampered_db_run = _copy_and_tamper_db(batch.run_dir, tmp_path / "tampered_db_run")
    with pytest.raises((ExperimentalEvaluationError, ExperimentalRunnerError)):
        evaluate_batch_run(tampered_db_run, REPO_ROOT)

    corrupt_manifest_run = tmp_path / "corrupt_manifest_run"
    shutil.copytree(batch.run_dir, corrupt_manifest_run)
    (corrupt_manifest_run / RUN_MANIFEST_FILENAME).write_text("{corrupt", encoding="utf-8")
    with pytest.raises((ExperimentalEvaluationError, ExperimentalRunnerError)):
        evaluate_batch_run(corrupt_manifest_run, REPO_ROOT)


# ---------------------------------------------------------------------------
# 3. M08 timing benchmark and zero-denominator / path-safety checks
# ---------------------------------------------------------------------------


def test_timing_defaults_and_zero_denominator_safety() -> None:
    assert DEFAULT_WARMUP_REPS == 3
    assert DEFAULT_MEASURED_REPS == 30
    assert DEFAULT_TIMING_SCENARIOS == ("A-OUT-01", "A-IN-01", "A-IN-03", "A-ENH-05")
    assert DEFAULT_TIMING_DOMAINS == ("UC01", "UC02")
    assert len(DEFAULT_TIMING_SCENARIOS) * len(DEFAULT_TIMING_DOMAINS) * 2 * DEFAULT_MEASURED_REPS == 480

    assert _relative_overhead_pct(0.0, 1.5) is None
    assert _relative_overhead_pct(-1.0, 1.5) is None
    assert _relative_overhead_pct(None, 1.5) is None
    assert _relative_overhead_pct(2.0, None) is None
    assert _relative_overhead_pct(2.0, 2.5) == pytest.approx(25.0)


def test_timing_benchmark_small_export_and_path_guards(tmp_path: Path) -> None:
    report = run_timing_benchmark(
        REPO_ROOT,
        warmup_reps=1,
        measured_reps=2,
        purpose=RunPurpose.VERIFICATION,
    )
    assert report.contains_summative_results is False
    assert report.clock_source == "time.perf_counter_ns"
    assert report.alternating_order is True
    assert report.planned_measured_runs == 32
    assert report.actual_measured_runs == 32
    assert len(report.warmup_observations) == 16
    assert len(report.measured_observations) == 32

    pair_orders: dict[tuple[str, str], dict[int, set[str]]] = {}
    for obs in report.measured_observations:
        assert obs.is_warmup is False
        assert obs.decision_registration_ns > 0
        assert obs.decision_registration_ms > 0.0
        assert math.isfinite(obs.decision_registration_ms)
        pair_orders.setdefault((obs.scenario_id, obs.domain_id), {}).setdefault(
            obs.repetition_index, set()
        ).add(obs.pair_execution_order)

    for orders_by_rep in pair_orders.values():
        assert set(orders_by_rep.keys()) == {0, 1}
        assert len(orders_by_rep[0]) == 1
        assert len(orders_by_rep[1]) == 1
        assert (orders_by_rep[0] | orders_by_rep[1]) == {"B1_FIRST", "P1_FIRST"}

    for cell in report.cell_summaries:
        stats = cell.decision_registration
        assert stats.count == 2
        for value in (
            stats.min_ms,
            stats.q1_ms,
            stats.median_ms,
            stats.q3_ms,
            stats.iqr_ms,
            stats.p95_ms,
            stats.max_ms,
        ):
            assert value is not None and math.isfinite(value)

    enh_pairs = [p for p in report.paired_summaries if p.scenario_id == "A-ENH-05"]
    assert len(enh_pairs) == 2
    assert all(p.workflow_paths_differ is True for p in enh_pairs)
    assert any("A-ENH-05" in note and "differ" in note for note in report.discrepancies)

    out_dir = tmp_path / "timing_out"
    report_path = write_timing_report(report, out_dir, repo_root=REPO_ROOT)
    assert report_path == out_dir / TIMING_REPORT_FILENAME
    assert list(out_dir.rglob("*.sqlite3")) == []

    parsed = json.loads(report_path.read_text(encoding="utf-8"), parse_constant=_reject_non_finite)
    _assert_keys_sorted_recursive(parsed)
    assert parsed["contains_summative_results"] is False

    existing_dir = tmp_path / "existing_timing_dir"
    existing_dir.mkdir()
    real_target = tmp_path / "real_timing_target"
    real_target.mkdir()
    symlink_out = tmp_path / "symlink_timing_out"
    symlink_out.symlink_to(real_target, target_is_directory=True)

    for bad_out in (
        existing_dir,
        REPO_ROOT,
        REPO_ROOT / "src" / "never_created_timing",
        symlink_out,
    ):
        with pytest.raises(ExperimentalTimingError):
            write_timing_report(report, bad_out, repo_root=REPO_ROOT)


# ---------------------------------------------------------------------------
# 4. CLI entrypoint (scripts/evaluate_experiments.py)
# ---------------------------------------------------------------------------


def test_evaluate_cli_help_and_eval_and_timing(
    tmp_path: Path,
    full_batch_context: tuple[BatchExecutionResult, EvaluationReport, dict[str, bytes], dict[str, bytes]],
) -> None:
    batch, _, _, _ = full_batch_context

    help_proc = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_proc.returncode == 0
    assert "evaluate_experiments.py" in help_proc.stdout

    eval_out = tmp_path / "cli_eval_out"
    eval_proc = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            "--run-dir",
            str(batch.run_dir),
            "--output-dir",
            str(eval_out),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert eval_proc.returncode == 0, eval_proc.stderr
    eval_summary = json.loads(eval_proc.stdout, parse_constant=_reject_non_finite)
    assert eval_summary["contains_summative_results"] is False
    assert eval_summary["evaluation"]["scheduled_cell_count"] == 252
    assert eval_summary["evaluation"]["intact_database_count"] == 252
    assert eval_summary["evaluation"]["focal_observation_count"] == 300
    assert eval_summary["evaluation"]["integrity_errors"]["total"] == 0
    assert (eval_out / EVALUATION_REPORT_FILENAME).is_file()

    tampered_dir = _copy_and_tamper_db(batch.run_dir, tmp_path / "cli_tampered_run")
    tampered_out = tmp_path / "cli_tampered_out"
    tampered_proc = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            "--run-dir",
            str(tampered_dir),
            "--output-dir",
            str(tampered_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    # verify_batch_run() raises ExperimentalRunnerError (subclass of ExperimentalHarnessError),
    # which scripts/evaluate_experiments.py maps to exit code 2 (fail-closed before report write).
    assert tampered_proc.returncode == 2
    assert "ERROR:" in tampered_proc.stderr
    assert not (tampered_out / EVALUATION_REPORT_FILENAME).exists()

    existing_out = tmp_path / "cli_existing_out"
    existing_out.mkdir()
    for bad_args in (
        ["--run-dir", str(batch.run_dir), "--output-dir", str(existing_out)],
        ["--run-dir", str(batch.run_dir), "--output-dir", str(REPO_ROOT / "src" / "never_created_cli")],
        ["--run-dir", str(batch.run_dir)],
        [],
    ):
        bad_proc = subprocess.run(
            [sys.executable, str(CLI_SCRIPT), *bad_args],
            capture_output=True,
            text=True,
            check=False,
        )
        assert bad_proc.returncode == 2

    timing_out = tmp_path / "cli_timing_out"
    timing_proc = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            "--run-timing",
            "--warmup-reps",
            "1",
            "--measured-reps",
            "1",
            "--timing-output-dir",
            str(timing_out),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert timing_proc.returncode == 0, timing_proc.stderr
    timing_summary = json.loads(timing_proc.stdout, parse_constant=_reject_non_finite)
    assert timing_summary["contains_summative_results"] is False
    assert timing_summary["timing"]["planned_measured_runs"] == 16
    assert timing_summary["timing"]["actual_measured_runs"] == 16
    assert (timing_out / TIMING_REPORT_FILENAME).is_file()
