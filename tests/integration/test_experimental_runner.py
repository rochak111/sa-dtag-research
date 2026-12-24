"""Integration tests for deterministic batch execution runner and CLI (04.06.06.07-08)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from sa_dtag.simulation.experimental_adapters import DEFAULT_ROUTE_ADAPTERS
from sa_dtag.simulation.experimental_harness import (
    ExperimentalRoute,
    RouteDispatcher,
    RouteNotImplementedError,
)
from sa_dtag.simulation.experimental_runner import (
    BASELINE_MANIFEST_RELPATH,
    PROVENANCE_FILENAME,
    RUN_MANIFEST_FILENAME,
    RUN_SPEC_FILENAME,
    TRACKED_CONFIG_FILES,
    CellExecutionStatus,
    ExperimentalRunnerError,
    RunPurpose,
    execute_batch,
    plan_batch,
    verify_batch_run,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_SCRIPT = REPO_ROOT / "scripts" / "run_experiments.py"

FORBIDDEN_ORACLE_KEYS = frozenset({
    "oracle",
    "expected",
    "expected_outcome",
    "expected_status",
    "verdict",
    "reference_classification",
    "reference_classifications",
})


def _collect_keys(obj: object) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            keys.add(str(key))
            keys.update(_collect_keys(value))
    elif isinstance(obj, list):
        for item in obj:
            keys.update(_collect_keys(item))
    return keys


def test_plan_batch_full_inventory_creates_no_files(tmp_path: Path):
    run_root = tmp_path / "never_created"
    planned = plan_batch(REPO_ROOT, run_root=run_root)
    summary = planned.summary

    assert not run_root.exists()
    assert summary.scheduled_count == 252
    assert summary.family_counts == {
        "A-ENF": 56,
        "A-ENH": 52,
        "A-IN": 60,
        "A-OUT": 56,
        "B-LOOP": 28,
    }
    assert summary.domain_counts == {"UC01": 126, "UC02": 126}
    assert summary.variant_counts == {"B1": 126, "P1": 126}
    assert summary.mode_counts == {"CLOSED_LOOP": 28, "ISOLATED": 224}
    assert len(summary.route_counts) == len(ExperimentalRoute)
    assert set(summary.implemented_routes) == set(ExperimentalRoute)
    assert summary.manifest_status == "FROZEN_FOR_SUMMATIVE_EXECUTION"
    assert summary.summative_freeze is True


def test_execute_batch_reproducible_and_tamper_evident(tmp_path: Path):
    scenarios = (
        "A-OUT-01",
        "A-IN-01",
        "A-IN-11",
        "A-ENH-08",
        "A-ENF-01",
        "A-ENF-04",
        "A-ENF-08",
        "A-ENF-11",
        "A-ENF-12",
        "A-ENF-13",
        "B-LOOP-06",
        "B-LOOP-07",
    )
    planned = plan_batch(
        REPO_ROOT,
        scenario_ids=scenarios,
        domain_ids=("UC01",),
    )
    assert planned.summary.scheduled_count == 24
    assert len(planned.summary.route_counts) == len(ExperimentalRoute)

    res_a = execute_batch(
        planned.catalogue,
        planned.run_spec,
        run_root=tmp_path / "run_a",
        purpose=RunPurpose.VERIFICATION,
    )
    res_b = execute_batch(
        planned.catalogue,
        planned.run_spec,
        run_root=tmp_path / "run_b",
        purpose=RunPurpose.VERIFICATION,
    )

    assert res_a.manifest.run_id == res_b.manifest.run_id
    assert res_a.manifest.schedule_sha256 == res_b.manifest.schedule_sha256
    assert res_a.manifest.outcomes_sha256 == res_b.manifest.outcomes_sha256
    assert res_a.manifest.executed_count == 24
    assert res_a.manifest.failed_count == 0
    assert res_a.manifest.aborted_early is False

    # Run schedules are deterministic byte-for-byte; cell records match on every
    # field (including logical_state_sha256) except raw SQLite bytes that carry
    # schema_migrations.applied_at.
    assert res_a.run_spec_path.read_bytes() == res_b.run_spec_path.read_bytes()
    for cell_a, cell_b in zip(res_a.manifest.cells, res_b.manifest.cells, strict=True):
        assert cell_a.logical_state_sha256 is not None
        assert cell_a.logical_state_sha256 == cell_b.logical_state_sha256
        assert cell_a.model_dump(exclude={"database_sha256", "database_size_bytes"}) == (
            cell_b.model_dump(exclude={"database_sha256", "database_size_bytes"})
        )

    # Provenance tracks frozen inputs without changing verification purpose.
    assert res_a.provenance.summative_freeze is True
    assert res_a.provenance.purpose == RunPurpose.VERIFICATION
    assert res_a.provenance.manifest_status == "FROZEN_FOR_SUMMATIVE_EXECUTION"
    for relpath in (*TRACKED_CONFIG_FILES, BASELINE_MANIFEST_RELPATH):
        assert relpath in res_a.provenance.tracked_file_sha256

    # Zero oracle/verdict fields appear anywhere in serialized run artifacts.
    for filename in (RUN_SPEC_FILENAME, RUN_MANIFEST_FILENAME, PROVENANCE_FILENAME):
        data = json.loads((res_a.run_dir / filename).read_text(encoding="utf-8"))
        assert not (_collect_keys(data) & FORBIDDEN_ORACLE_KEYS)

    summary = verify_batch_run(
        res_a.run_dir,
        expected_baseline_sha256=planned.catalogue.baseline_manifest_sha256,
        expected_experimental_sha256=planned.catalogue.experimental_manifest_sha256,
        expected_outcomes_sha256=res_a.manifest.outcomes_sha256,
    )
    assert summary.verified_database_count == 24
    assert summary.failed_count == 0

    # Tampering with a cell SQLite file is detected.
    sample_cell = res_a.manifest.cells[0]
    assert sample_cell.database_relpath is not None
    sample_db = res_a.run_dir / sample_cell.database_relpath
    sample_db.write_bytes(sample_db.read_bytes() + b"\x00")
    with pytest.raises(ExperimentalRunnerError, match="size mismatch"):
        verify_batch_run(res_a.run_dir)

    # Tampering with run_manifest.json is detected.
    manifest_json = json.loads(res_b.run_manifest_path.read_text(encoding="utf-8"))
    manifest_json["outcomes_sha256"] = "0" * 64
    res_b.run_manifest_path.write_text(json.dumps(manifest_json), encoding="utf-8")
    with pytest.raises(ExperimentalRunnerError, match="failed contract validation"):
        verify_batch_run(res_b.run_dir)


def test_execute_batch_full_252_cells_and_verify(tmp_path: Path):
    planned = plan_batch(REPO_ROOT)
    result = execute_batch(
        planned.catalogue,
        planned.run_spec,
        run_root=tmp_path / "full_run",
        purpose=RunPurpose.VERIFICATION,
    )
    manifest = result.manifest

    assert manifest.scheduled_count == 252
    assert manifest.executed_count == 252
    assert manifest.failed_count == 0
    assert manifest.aborted_early is False
    assert manifest.isolated_cell_count == 224
    assert manifest.closed_loop_cell_count == 28
    assert manifest.closed_loop_step_count == 76
    assert manifest.isolated_cell_count + manifest.closed_loop_step_count == 300

    verified = verify_batch_run(result.run_dir)
    assert verified.verified_database_count == 252
    assert verified.outcomes_sha256 == manifest.outcomes_sha256


def test_batch_safety_rejections_and_route_gating(tmp_path: Path):
    planned = plan_batch(
        REPO_ROOT,
        scenario_ids=("A-OUT-01",),
        domain_ids=("UC01",),
        variants=("B1",),
    )

    # Unimplemented routes fail before creating any run directory.
    target_root = tmp_path / "gated_run"
    with pytest.raises(RouteNotImplementedError):
        execute_batch(
            planned.catalogue,
            planned.run_spec,
            run_root=target_root,
            dispatcher=RouteDispatcher(),
        )
    assert not target_root.exists()

    # Protected repository paths and :memory: are rejected.
    with pytest.raises(ExperimentalRunnerError, match="valid filesystem"):
        execute_batch(planned.catalogue, planned.run_spec, run_root=":memory:")
    with pytest.raises(ExperimentalRunnerError, match="repository root"):
        execute_batch(planned.catalogue, planned.run_spec, run_root=REPO_ROOT)
    with pytest.raises(ExperimentalRunnerError, match="protected repository"):
        execute_batch(
            planned.catalogue,
            planned.run_spec,
            run_root=REPO_ROOT / "src" / "bad_runs",
        )

    # Re-running the same schedule into the same run_root is refused.
    fresh_root = tmp_path / "exclusive_run"
    execute_batch(planned.catalogue, planned.run_spec, run_root=fresh_root)
    with pytest.raises(ExperimentalRunnerError, match="existing run directory"):
        execute_batch(planned.catalogue, planned.run_spec, run_root=fresh_root)


def test_batch_records_adapter_failure_and_fail_fast(tmp_path: Path):
    def _boom_adapter(context):
        raise RuntimeError(f"Injected runner fault for {context.case.case_id}")

    adapters = dict(DEFAULT_ROUTE_ADAPTERS)
    adapters[ExperimentalRoute.OUT_DIRECT] = _boom_adapter
    dispatcher = RouteDispatcher(adapters)

    planned = plan_batch(
        REPO_ROOT,
        scenario_ids=("A-OUT-01", "A-IN-01"),
        domain_ids=("UC01",),
        variants=("B1",),
    )
    assert planned.summary.scheduled_count == 2

    # Without fail_fast: records failure on A-OUT-01 and still executes A-IN-01.
    full_res = execute_batch(
        planned.catalogue,
        planned.run_spec,
        run_root=tmp_path / "continue_on_error",
        dispatcher=dispatcher,
        fail_fast=False,
    )
    assert full_res.manifest.executed_count == 1
    assert full_res.manifest.failed_count == 1
    assert full_res.manifest.aborted_early is False
    failed_cell = full_res.manifest.cells[0]
    assert failed_cell.status == CellExecutionStatus.FAILED
    assert failed_cell.error is not None
    assert failed_cell.error.exception_type == "RuntimeError"
    assert "Injected runner fault" in failed_cell.error.message
    verify_batch_run(full_res.run_dir)

    # With fail_fast: stops after first failure and writes valid partial manifest.
    ff_res = execute_batch(
        planned.catalogue,
        planned.run_spec,
        run_root=tmp_path / "fail_fast",
        dispatcher=dispatcher,
        fail_fast=True,
    )
    assert ff_res.manifest.executed_count == 0
    assert ff_res.manifest.failed_count == 1
    assert ff_res.manifest.aborted_early is True
    assert len(ff_res.manifest.cells) == 1
    verify_batch_run(ff_res.run_dir)


def test_cli_dry_run_execute_and_verify_roundtrip(tmp_path: Path):
    # Dry run creates no files and reports the full 252-cell schedule.
    dry = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "--dry-run", "--json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry.returncode == 0, dry.stderr
    dry_payload = json.loads(dry.stdout)
    assert dry_payload["scheduled_count"] == 252
    assert dry_payload["summative_freeze"] is True
    assert dry_payload["manifest_status"] == "FROZEN_FOR_SUMMATIVE_EXECUTION"

    # Execute subset supporting both comma-separated and repeated flags.
    run_root = tmp_path / "cli_runs"
    exec_proc = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            "--run-root",
            str(run_root),
            "--scenario",
            "A-OUT-01,A-ENF-11",
            "--scenario",
            "B-LOOP-07",
            "--domain",
            "UC01",
            "--variant",
            "B1,P1",
            "--json",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert exec_proc.returncode == 0, exec_proc.stderr
    exec_payload = json.loads(exec_proc.stdout)
    assert exec_payload["executed_count"] == 6
    assert exec_payload["failed_count"] == 0

    run_dir = Path(exec_payload["run_dir"])
    verify_proc = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "--verify-run", str(run_dir), "--json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert verify_proc.returncode == 0, verify_proc.stderr
    verify_payload = json.loads(verify_proc.stdout)
    assert verify_payload["verified_database_count"] == 6
    assert verify_payload["outcomes_sha256"] == exec_payload["outcomes_sha256"]

    # Duplicate execution into the same run_root exits 2.
    dup_proc = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            "--run-root",
            str(run_root),
            "--scenario",
            "A-OUT-01,A-ENF-11",
            "--scenario",
            "B-LOOP-07",
            "--domain",
            "UC01",
            "--variant",
            "B1,P1",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert dup_proc.returncode == 2

    # Missing --run-root without --dry-run / --verify-run exits 2.
    missing_root = subprocess.run(
        [sys.executable, str(CLI_SCRIPT)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing_root.returncode == 2

    # Unknown scenario exits 2.
    bad_scenario = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "--dry-run", "--scenario", "UNKNOWN-99"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_scenario.returncode == 2
