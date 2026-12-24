"""Deterministic batch execution runner and verifier (04.06.06.07).

Executes verified SA-DTAG experimental schedules across all ten routes using
isolated cell SQLite databases, writes deterministic oracle-free run manifests
separately from runtime provenance, and verifies persisted run directories
without mutating them.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
import hashlib
import json
from pathlib import Path
import platform
import re
import sqlite3
import subprocess
from typing import Literal, Self

from pydantic import Field, StrictBool, StrictInt, StrictStr, model_validator

from sa_dtag.schemas.authority import SHA256Digest
from sa_dtag.schemas.common import BaseContract, Identifier, UtcTimestamp
from sa_dtag.schemas.governance import ExperimentalVariant
from sa_dtag.schemas.requests import contract_digest
from sa_dtag.simulation.experimental_adapters import (
    build_default_dispatcher,
    make_configuration_provider,
    make_policy_provider,
)
from sa_dtag.simulation.experimental_harness import (
    DRAFT_EXPERIMENTAL_MANIFEST_SHA256,
    SQLITE_SIDECAR_SUFFIXES,
    DomainID,
    EnforcementFault,
    ExecutionMode,
    ExperimentalCaseSpec,
    ExperimentalHarnessError,
    ExperimentalRoute,
    FixtureCatalogue,
    HarnessRunSpec,
    PhaseEnvelope,
    RegistrationPhase,
    RouteDispatcher,
    ScenarioFamily,
    build_run_spec,
    execute_case,
    load_experimental_catalogue,
    select_cases,
)


RUN_SPEC_FILENAME = "run_spec.json"
RUN_MANIFEST_FILENAME = "run_manifest.json"
PROVENANCE_FILENAME = "provenance.json"

TRACKED_CONFIG_FILES: tuple[str, ...] = (
    "configs/domains/uc01.yaml",
    "configs/domains/uc02.yaml",
    "configs/domains/shared_feedback_v1.yaml",
    "configs/policies/shared_rules_v1.yaml",
    "configs/policies/p1_enhanced_rules_v1.yaml",
    "configs/variants/b1_v1.yaml",
    "configs/variants/p1_v1.yaml",
)

BASELINE_MANIFEST_RELPATH = "datasets/synthetic/generated/v1/manifest.json"

_PROTECTED_REPO_SUBDIRS: tuple[str, ...] = (
    "src",
    "configs",
    "datasets",
    "docs",
    "scripts",
    "tests",
    ".git",
)

_SHA256_CHUNK_BYTES = 65536
_SCHEMA_MIGRATION_INSERT_RE = re.compile(
    r"""^(INSERT INTO "schema_migrations" VALUES\(.*),'\d{4}-\d{2}-\d{2}T[^']+'\);$"""
)
_MIGRATION_APPLIED_AT_SENTINEL = "'<WALL_CLOCK_APPLIED_AT>'"


class ExperimentalRunnerError(ExperimentalHarnessError):
    """Raised when batch planning, path safety, persistence, or verification fails."""


class CellExecutionStatus(StrEnum):
    EXECUTED = "EXECUTED"
    FAILED = "FAILED"


class RunPurpose(StrEnum):
    VERIFICATION = "VERIFICATION"
    FORMATIVE_PILOT = "FORMATIVE_PILOT"
    SUMMATIVE_CANDIDATE = "SUMMATIVE_CANDIDATE"


class CellFailureRecord(BaseContract):
    """Captured exception details for an unexpected cell execution failure."""

    exception_type: StrictStr
    message: StrictStr


class BatchCellRecord(BaseContract):
    """Deterministic, oracle-free execution record for one experimental cell."""

    case_id: Identifier
    fixture_id: Identifier
    scenario_id: Identifier
    family: ScenarioFamily
    domain_id: DomainID
    variant: ExperimentalVariant
    mode: ExecutionMode
    route: ExperimentalRoute
    registration_phase: RegistrationPhase | None = None
    fault: EnforcementFault = "NONE"

    fixture_sha256: SHA256Digest
    seed_sha256: SHA256Digest
    plan_sha256: SHA256Digest | None = None

    status: CellExecutionStatus
    database_relpath: StrictStr | None = None
    database_sha256: SHA256Digest | None = None
    database_size_bytes: StrictInt | None = Field(default=None, ge=0)
    logical_state_sha256: SHA256Digest | None = None
    database_sidecars: tuple[StrictStr, ...] = ()
    phase_records: tuple[PhaseEnvelope, ...] = ()
    error: CellFailureRecord | None = None

    @model_validator(mode="after")
    def validate_cell_record(self) -> Self:
        db_fields = (
            self.database_relpath,
            self.database_sha256,
            self.database_size_bytes,
        )
        all_set = all(value is not None for value in db_fields)
        none_set = all(value is None for value in db_fields)

        if self.status == CellExecutionStatus.EXECUTED:
            if self.error is not None:
                raise ValueError("EXECUTED cell record must not carry an error.")
            if not all_set or self.logical_state_sha256 is None:
                raise ValueError(
                    "EXECUTED cell record requires database_relpath, "
                    "database_sha256, database_size_bytes, and "
                    "logical_state_sha256."
                )
        else:
            if self.error is None:
                raise ValueError("FAILED cell record requires error details.")
            if not (all_set or none_set):
                raise ValueError(
                    "FAILED cell database metadata must be either all populated or all None."
                )

        if self.database_relpath is not None:
            rel = Path(self.database_relpath)
            if rel.is_absolute() or ".." in rel.parts or not rel.parts:
                raise ValueError(
                    f"database_relpath must be a safe relative path: {self.database_relpath!r}"
                )

        return self


class _DeterministicCellDigestItem(BaseContract):
    """Cell fields hashed into outcomes_sha256 (excludes raw file timestamp bytes)."""

    case_id: Identifier
    fixture_id: Identifier
    scenario_id: Identifier
    family: ScenarioFamily
    domain_id: DomainID
    variant: ExperimentalVariant
    mode: ExecutionMode
    route: ExperimentalRoute
    registration_phase: RegistrationPhase | None = None
    fault: EnforcementFault = "NONE"

    fixture_sha256: SHA256Digest
    seed_sha256: SHA256Digest
    plan_sha256: SHA256Digest | None = None

    status: CellExecutionStatus
    database_relpath: StrictStr | None = None
    database_sidecars: tuple[StrictStr, ...] = ()
    logical_state_sha256: SHA256Digest | None = None
    phase_records: tuple[PhaseEnvelope, ...] = ()
    error: CellFailureRecord | None = None


def _to_digest_item(cell: BatchCellRecord) -> _DeterministicCellDigestItem:
    return _DeterministicCellDigestItem(
        case_id=cell.case_id,
        fixture_id=cell.fixture_id,
        scenario_id=cell.scenario_id,
        family=cell.family,
        domain_id=cell.domain_id,
        variant=cell.variant,
        mode=cell.mode,
        route=cell.route,
        registration_phase=cell.registration_phase,
        fault=cell.fault,
        fixture_sha256=cell.fixture_sha256,
        seed_sha256=cell.seed_sha256,
        plan_sha256=cell.plan_sha256,
        status=cell.status,
        database_relpath=cell.database_relpath,
        database_sidecars=cell.database_sidecars,
        logical_state_sha256=cell.logical_state_sha256,
        phase_records=cell.phase_records,
        error=cell.error,
    )


class _OutcomesDigestPayload(BaseContract):
    """Canonical payload hashed to produce deterministic outcomes_sha256."""

    manifest_version: Literal["v1"]
    run_id: Identifier
    schedule_sha256: SHA256Digest
    baseline_manifest_sha256: SHA256Digest
    experimental_manifest_sha256: SHA256Digest
    scheduled_count: StrictInt
    aborted_early: StrictBool
    cells: tuple[_DeterministicCellDigestItem, ...]


class BatchRunManifest(BaseContract):
    """Deterministic run manifest excluding wall-clock and host-specific metadata."""

    manifest_version: Literal["v1"] = "v1"
    run_id: Identifier
    schedule_sha256: SHA256Digest
    baseline_manifest_sha256: SHA256Digest
    experimental_manifest_sha256: SHA256Digest
    outcomes_sha256: SHA256Digest

    scheduled_count: StrictInt = Field(ge=1)
    executed_count: StrictInt = Field(ge=0)
    failed_count: StrictInt = Field(ge=0)
    aborted_early: StrictBool = False

    isolated_cell_count: StrictInt = Field(ge=0)
    closed_loop_cell_count: StrictInt = Field(ge=0)
    closed_loop_step_count: StrictInt = Field(ge=0)
    observed_phase_count: StrictInt = Field(ge=0)

    family_counts: dict[str, StrictInt]
    domain_counts: dict[str, StrictInt]
    variant_counts: dict[str, StrictInt]
    route_counts: dict[str, StrictInt]
    mode_counts: dict[str, StrictInt]

    cells: tuple[BatchCellRecord, ...]

    @model_validator(mode="after")
    def validate_manifest(self) -> Self:
        expected_run_id = f"RUN-{self.schedule_sha256[:16]}"
        if self.run_id != expected_run_id:
            raise ValueError("run_id does not match schedule_sha256.")

        case_ids = [cell.case_id for cell in self.cells]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("Duplicate case_id in batch run manifest.")

        executed = sum(
            cell.status == CellExecutionStatus.EXECUTED for cell in self.cells
        )
        failed = sum(cell.status == CellExecutionStatus.FAILED for cell in self.cells)
        if self.executed_count != executed or self.failed_count != failed:
            raise ValueError("executed_count/failed_count do not match cell statuses.")
        if executed + failed != len(self.cells):
            raise ValueError("Cell status counts do not sum to len(cells).")
        if len(self.cells) > self.scheduled_count:
            raise ValueError("Manifest contains more cells than scheduled_count.")
        if not self.aborted_early and len(self.cells) != self.scheduled_count:
            raise ValueError("Non-aborted run must contain all scheduled cells.")

        isolated_count = sum(cell.mode == ExecutionMode.ISOLATED for cell in self.cells)
        closed_loop_count = sum(
            cell.mode == ExecutionMode.CLOSED_LOOP for cell in self.cells
        )
        closed_loop_steps = sum(
            len(cell.phase_records)
            for cell in self.cells
            if cell.mode == ExecutionMode.CLOSED_LOOP
        )
        total_phases = sum(len(cell.phase_records) for cell in self.cells)

        if (
            self.isolated_cell_count != isolated_count
            or self.closed_loop_cell_count != closed_loop_count
            or self.closed_loop_step_count != closed_loop_steps
            or self.observed_phase_count != total_phases
        ):
            raise ValueError("Observed mode/phase counts do not match cell records.")

        expected_counts = {
            "family_counts": _sorted_counter(cell.family.value for cell in self.cells),
            "domain_counts": _sorted_counter(cell.domain_id for cell in self.cells),
            "variant_counts": _sorted_counter(
                cell.variant.value for cell in self.cells
            ),
            "route_counts": _sorted_counter(cell.route.value for cell in self.cells),
            "mode_counts": _sorted_counter(cell.mode.value for cell in self.cells),
        }
        for field_name, expected in expected_counts.items():
            if getattr(self, field_name) != expected:
                raise ValueError(f"{field_name} does not match cell records.")

        expected_digest = contract_digest(
            _OutcomesDigestPayload(
                manifest_version=self.manifest_version,
                run_id=self.run_id,
                schedule_sha256=self.schedule_sha256,
                baseline_manifest_sha256=self.baseline_manifest_sha256,
                experimental_manifest_sha256=self.experimental_manifest_sha256,
                scheduled_count=self.scheduled_count,
                aborted_early=self.aborted_early,
                cells=tuple(_to_digest_item(cell) for cell in self.cells),
            )
        )
        if self.outcomes_sha256 != expected_digest:
            raise ValueError("outcomes_sha256 does not match manifest contents.")

        return self


class RunProvenance(BaseContract):
    """Runtime provenance recorded alongside a deterministic batch run manifest."""

    provenance_version: Literal["v1"] = "v1"
    run_id: Identifier
    schedule_sha256: SHA256Digest
    outcomes_sha256: SHA256Digest
    purpose: RunPurpose
    manifest_status: StrictStr
    summative_freeze: StrictBool
    executed_at_utc: UtcTimestamp
    python_version: StrictStr
    sqlite_version: StrictStr
    platform: StrictStr
    git_commit: StrictStr | None = None
    git_dirty: StrictBool | None = None
    tracked_file_sha256: dict[str, SHA256Digest]


class BatchPlanSummary(BaseContract):
    """Dry-run summary of a validated deterministic execution schedule."""

    run_id: Identifier
    schedule_sha256: SHA256Digest
    baseline_manifest_sha256: SHA256Digest
    experimental_manifest_sha256: SHA256Digest
    manifest_status: StrictStr
    summative_freeze: StrictBool
    scheduled_count: StrictInt = Field(ge=1)
    family_counts: dict[str, StrictInt]
    domain_counts: dict[str, StrictInt]
    variant_counts: dict[str, StrictInt]
    route_counts: dict[str, StrictInt]
    mode_counts: dict[str, StrictInt]
    implemented_routes: tuple[ExperimentalRoute, ...]


class BatchVerificationSummary(BaseContract):
    """Integrity verification summary for a persisted batch run directory."""

    run_id: Identifier
    run_dir: StrictStr
    schedule_sha256: SHA256Digest
    outcomes_sha256: SHA256Digest
    run_manifest_sha256: SHA256Digest
    scheduled_count: StrictInt
    executed_count: StrictInt
    failed_count: StrictInt
    aborted_early: StrictBool
    verified_database_count: StrictInt
    purpose: RunPurpose
    manifest_status: StrictStr
    summative_freeze: StrictBool


@dataclass(frozen=True)
class PlannedBatch:
    """Loaded catalogue, validated run schedule, and dry-run metadata."""

    catalogue: FixtureCatalogue
    run_spec: HarnessRunSpec
    summary: BatchPlanSummary


@dataclass(frozen=True)
class BatchExecutionResult:
    """Persisted batch execution outputs and paths."""

    run_dir: Path
    run_spec_path: Path
    run_manifest_path: Path
    provenance_path: Path
    run_spec: HarnessRunSpec
    manifest: BatchRunManifest
    provenance: RunProvenance


def _sorted_counter(values: Iterable[str]) -> dict[str, int]:
    counts = Counter(values)
    return {key: counts[key] for key in sorted(counts)}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_SHA256_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_json_bytes(contract: BaseContract) -> bytes:
    payload = contract.model_dump(mode="json")
    return (
        json.dumps(
            payload,
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def _write_json_exclusive(path: Path, contract: BaseContract) -> None:
    raw = _canonical_json_bytes(contract)
    try:
        with path.open("xb") as handle:
            handle.write(raw)
    except FileExistsError as error:
        raise ExperimentalRunnerError(
            f"Refusing to overwrite existing run artifact: {path}"
        ) from error


def _read_manifest_metadata(manifest_path: Path) -> tuple[str, bool]:
    parsed = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        raise ExperimentalRunnerError(
            f"Experimental manifest root must be a JSON object: {manifest_path}"
        )
    status = parsed.get("status", "UNKNOWN")
    if not isinstance(status, str) or not status.strip():
        raise ExperimentalRunnerError(
            f"Experimental manifest contains invalid status: {status!r}"
        )
    summative_freeze = parsed.get("summative_freeze", False)
    if not isinstance(summative_freeze, bool):
        raise ExperimentalRunnerError(
            "Experimental manifest field 'summative_freeze' must be a boolean."
        )
    return status, summative_freeze


def _validate_run_root(
    run_root: str | Path,
    *,
    repo_root: Path | None = None,
) -> Path:
    raw_text = str(run_root).strip()
    if not raw_text or raw_text == ":memory:":
        raise ExperimentalRunnerError(
            "A valid filesystem run_root directory is required."
        )

    raw_path = Path(run_root).expanduser()
    if raw_path.is_symlink():
        raise ExperimentalRunnerError(f"Refusing symlink run_root: {raw_path}")

    resolved = raw_path.resolve(strict=False)
    if resolved.exists() and not resolved.is_dir():
        raise ExperimentalRunnerError(
            f"run_root exists and is not a directory: {resolved}"
        )

    if repo_root is not None:
        resolved_repo = repo_root.resolve(strict=False)
        if resolved == resolved_repo:
            raise ExperimentalRunnerError(
                f"Refusing to use repository root directly as run_root: {resolved}"
            )
        for subdir in _PROTECTED_REPO_SUBDIRS:
            protected = resolved_repo / subdir
            if resolved == protected or resolved.is_relative_to(protected):
                raise ExperimentalRunnerError(
                    f"Refusing run_root inside protected repository directory "
                    f"'{subdir}': {resolved}"
                )

    return resolved


def _check_run_dir_available(run_root: Path, run_id: str) -> Path:
    run_dir = run_root / run_id
    if run_dir.is_symlink() or run_dir.exists():
        raise ExperimentalRunnerError(
            f"Refusing existing run directory (use a fresh --run-root): {run_dir}"
        )
    return run_dir


def _require_routes_registered(
    dispatcher: RouteDispatcher,
    cases: Iterable[ExperimentalCaseSpec],
) -> None:
    checked: set[ExperimentalRoute] = set()
    for case in cases:
        if case.route not in checked:
            dispatcher.require_adapter(case.route)
            checked.add(case.route)


def _collect_database_metadata(
    run_dir: Path,
    db_path: Path,
) -> tuple[str | None, str | None, int | None, tuple[str, ...]]:
    sidecars = tuple(
        f"{db_path.relative_to(run_dir).as_posix()}{suffix}"
        for suffix in SQLITE_SIDECAR_SUFFIXES
        if db_path.with_name(f"{db_path.name}{suffix}").exists()
        or db_path.with_name(f"{db_path.name}{suffix}").is_symlink()
    )
    if db_path.is_symlink() or not db_path.is_file():
        return None, None, None, sidecars

    resolved_dir = run_dir.resolve(strict=True)
    resolved_db = db_path.resolve(strict=True)
    if not resolved_db.is_relative_to(resolved_dir):
        raise ExperimentalRunnerError(
            f"Cell database escapes run directory: {resolved_db}"
        )

    relpath = resolved_db.relative_to(resolved_dir).as_posix()
    return (
        relpath,
        _sha256_file(resolved_db),
        resolved_db.stat().st_size,
        sidecars,
    )


def _compute_logical_state_sha256(db_path: Path) -> str:
    """Hash canonical SQLite logical dump, normalizing only schema_migrations.applied_at."""

    uri = f"{db_path.resolve(strict=True).as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        digest = hashlib.sha256()
        for line in connection.iterdump():
            if line.startswith('INSERT INTO "schema_migrations" VALUES('):
                line = _SCHEMA_MIGRATION_INSERT_RE.sub(
                    rf"\1,{_MIGRATION_APPLIED_AT_SENTINEL});",
                    line,
                )
            digest.update(line.encode("utf-8"))
            digest.update(b"\n")
        return digest.hexdigest()
    finally:
        connection.close()


def _inspect_git_state(repo_root: Path) -> tuple[str | None, bool | None]:
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if head.returncode != 0:
            return None, None
        commit = head.stdout.strip() or None

        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        dirty = bool(status.stdout.strip()) if status.returncode == 0 else None
        return commit, dirty
    except (OSError, subprocess.SubprocessError):
        return None, None


def _hash_tracked_inputs(catalogue: FixtureCatalogue) -> dict[str, str]:
    tracked: dict[str, str] = {}
    for relpath in (*TRACKED_CONFIG_FILES, BASELINE_MANIFEST_RELPATH):
        candidate = catalogue.repo_root / relpath
        if not candidate.is_file():
            raise ExperimentalRunnerError(
                f"Required provenance input file missing: {candidate}"
            )
        tracked[relpath] = _sha256_file(candidate)

    try:
        manifest_key = catalogue.manifest_path.resolve().relative_to(
            catalogue.repo_root.resolve()
        ).as_posix()
    except ValueError:
        manifest_key = catalogue.manifest_path.name
    tracked[manifest_key] = _sha256_file(catalogue.manifest_path)

    return {key: tracked[key] for key in sorted(tracked)}


def _build_manifest(
    run_spec: HarnessRunSpec,
    cells: list[BatchCellRecord],
    *,
    aborted_early: bool,
) -> BatchRunManifest:
    cell_tuple = tuple(cells)
    executed_count = sum(
        cell.status == CellExecutionStatus.EXECUTED for cell in cell_tuple
    )
    failed_count = sum(
        cell.status == CellExecutionStatus.FAILED for cell in cell_tuple
    )
    isolated_count = sum(cell.mode == ExecutionMode.ISOLATED for cell in cell_tuple)
    closed_loop_count = sum(
        cell.mode == ExecutionMode.CLOSED_LOOP for cell in cell_tuple
    )
    closed_loop_steps = sum(
        len(cell.phase_records)
        for cell in cell_tuple
        if cell.mode == ExecutionMode.CLOSED_LOOP
    )
    total_phases = sum(len(cell.phase_records) for cell in cell_tuple)

    outcomes_sha256 = contract_digest(
        _OutcomesDigestPayload(
            manifest_version="v1",
            run_id=run_spec.run_id,
            schedule_sha256=run_spec.schedule_sha256,
            baseline_manifest_sha256=run_spec.baseline_manifest_sha256,
            experimental_manifest_sha256=run_spec.experimental_manifest_sha256,
            scheduled_count=len(run_spec.cases),
            aborted_early=aborted_early,
            cells=tuple(_to_digest_item(cell) for cell in cell_tuple),
        )
    )

    return BatchRunManifest(
        manifest_version="v1",
        run_id=run_spec.run_id,
        schedule_sha256=run_spec.schedule_sha256,
        baseline_manifest_sha256=run_spec.baseline_manifest_sha256,
        experimental_manifest_sha256=run_spec.experimental_manifest_sha256,
        outcomes_sha256=outcomes_sha256,
        scheduled_count=len(run_spec.cases),
        executed_count=executed_count,
        failed_count=failed_count,
        aborted_early=aborted_early,
        isolated_cell_count=isolated_count,
        closed_loop_cell_count=closed_loop_count,
        closed_loop_step_count=closed_loop_steps,
        observed_phase_count=total_phases,
        family_counts=_sorted_counter(cell.family.value for cell in cell_tuple),
        domain_counts=_sorted_counter(cell.domain_id for cell in cell_tuple),
        variant_counts=_sorted_counter(cell.variant.value for cell in cell_tuple),
        route_counts=_sorted_counter(cell.route.value for cell in cell_tuple),
        mode_counts=_sorted_counter(cell.mode.value for cell in cell_tuple),
        cells=cell_tuple,
    )


def plan_batch(
    repo_root: str | Path,
    *,
    manifest_path: Path | None = None,
    expected_manifest_sha256: str = DRAFT_EXPERIMENTAL_MANIFEST_SHA256,
    families: Iterable[ScenarioFamily | str] | None = None,
    scenario_ids: Iterable[str] | None = None,
    domain_ids: Iterable[str] | None = None,
    variants: Iterable[ExperimentalVariant | str] | None = None,
    modes: Iterable[ExecutionMode | str] | None = None,
    routes: Iterable[ExperimentalRoute | str] | None = None,
    registration_phases: Iterable[RegistrationPhase | str] | None = None,
    dispatcher: RouteDispatcher | None = None,
    run_root: str | Path | None = None,
) -> PlannedBatch:
    """Load, filter, validate, and summarize a run schedule without writing files."""

    catalogue = load_experimental_catalogue(
        repo_root,
        manifest_path=manifest_path,
        expected_manifest_sha256=expected_manifest_sha256,
    )
    selected = select_cases(
        catalogue,
        families=families,
        scenario_ids=scenario_ids,
        domain_ids=domain_ids,
        variants=variants,
        modes=modes,
        routes=routes,
        registration_phases=registration_phases,
    )
    run_spec = build_run_spec(catalogue, selected)

    active_dispatcher = (
        build_default_dispatcher() if dispatcher is None else dispatcher
    )
    _require_routes_registered(active_dispatcher, run_spec.cases)

    if run_root is not None:
        validated_root = _validate_run_root(run_root, repo_root=catalogue.repo_root)
        _check_run_dir_available(validated_root, run_spec.run_id)

    manifest_status, summative_freeze = _read_manifest_metadata(catalogue.manifest_path)

    summary = BatchPlanSummary(
        run_id=run_spec.run_id,
        schedule_sha256=run_spec.schedule_sha256,
        baseline_manifest_sha256=run_spec.baseline_manifest_sha256,
        experimental_manifest_sha256=run_spec.experimental_manifest_sha256,
        manifest_status=manifest_status,
        summative_freeze=summative_freeze,
        scheduled_count=len(run_spec.cases),
        family_counts=_sorted_counter(case.family.value for case in run_spec.cases),
        domain_counts=_sorted_counter(case.domain_id for case in run_spec.cases),
        variant_counts=_sorted_counter(case.variant.value for case in run_spec.cases),
        route_counts=_sorted_counter(case.route.value for case in run_spec.cases),
        mode_counts=_sorted_counter(case.mode.value for case in run_spec.cases),
        implemented_routes=active_dispatcher.implemented_routes,
    )
    return PlannedBatch(catalogue=catalogue, run_spec=run_spec, summary=summary)


def execute_batch(
    catalogue: FixtureCatalogue,
    run_spec: HarnessRunSpec,
    *,
    run_root: str | Path,
    dispatcher: RouteDispatcher | None = None,
    policy_provider: object | None = None,
    configuration_provider: object | None = None,
    purpose: RunPurpose = RunPurpose.VERIFICATION,
    fail_fast: bool = False,
) -> BatchExecutionResult:
    """Execute all cases in run_spec into an exclusive fresh run directory."""

    active_dispatcher = (
        build_default_dispatcher() if dispatcher is None else dispatcher
    )
    _require_routes_registered(active_dispatcher, run_spec.cases)

    validated_root = _validate_run_root(run_root, repo_root=catalogue.repo_root)
    run_dir = _check_run_dir_available(validated_root, run_spec.run_id)

    active_policy_provider = (
        make_policy_provider(catalogue.repo_root)
        if policy_provider is None
        else policy_provider
    )
    active_configuration_provider = (
        make_configuration_provider(catalogue.repo_root)
        if configuration_provider is None
        else configuration_provider
    )

    manifest_status, summative_freeze = _read_manifest_metadata(catalogue.manifest_path)
    tracked_hashes = _hash_tracked_inputs(catalogue)
    git_commit, git_dirty = _inspect_git_state(catalogue.repo_root)
    executed_at_utc = datetime.now(timezone.utc)

    # Create run_dir exclusively only after all route, path, and metadata checks pass.
    try:
        run_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError as error:
        raise ExperimentalRunnerError(
            f"Refusing existing run directory: {run_dir}"
        ) from error

    run_spec_path = run_dir / RUN_SPEC_FILENAME
    run_manifest_path = run_dir / RUN_MANIFEST_FILENAME
    provenance_path = run_dir / PROVENANCE_FILENAME
    _write_json_exclusive(run_spec_path, run_spec)

    cells: list[BatchCellRecord] = []
    aborted_early = False

    for case in run_spec.cases:
        expected_db_path = run_dir / "cells" / case.case_id / "experiment.sqlite3"
        try:
            dispatch_result = execute_case(
                catalogue,
                run_spec,
                case.case_id,
                run_root=validated_root,
                dispatcher=active_dispatcher,
                policy_provider=active_policy_provider,
                configuration_provider=active_configuration_provider,
            )
            db_relpath, db_sha256, db_size, sidecars = _collect_database_metadata(
                run_dir,
                Path(dispatch_result.database_path),
            )
            if db_relpath is None or db_sha256 is None or db_size is None:
                raise ExperimentalRunnerError(
                    f"Executed cell database missing after completion: {case.case_id}"
                )
            logical_sha256 = _compute_logical_state_sha256(
                Path(dispatch_result.database_path)
            )
            cells.append(
                BatchCellRecord(
                    case_id=case.case_id,
                    fixture_id=case.fixture_id,
                    scenario_id=case.scenario_id,
                    family=case.family,
                    domain_id=case.domain_id,
                    variant=case.variant,
                    mode=case.mode,
                    route=case.route,
                    registration_phase=case.registration_phase,
                    fault=case.fault,
                    fixture_sha256=case.fixture_sha256,
                    seed_sha256=case.seed_sha256,
                    plan_sha256=case.plan_sha256,
                    status=CellExecutionStatus.EXECUTED,
                    database_relpath=db_relpath,
                    database_sha256=db_sha256,
                    database_size_bytes=db_size,
                    logical_state_sha256=logical_sha256,
                    database_sidecars=sidecars,
                    phase_records=dispatch_result.phase_records,
                )
            )
        except Exception as error:
            db_relpath, db_sha256, db_size, sidecars = _collect_database_metadata(
                run_dir,
                expected_db_path,
            )
            failed_logical_sha256: str | None = None
            if db_relpath is not None:
                try:
                    failed_logical_sha256 = _compute_logical_state_sha256(
                        expected_db_path
                    )
                except sqlite3.Error:
                    failed_logical_sha256 = None
            cells.append(
                BatchCellRecord(
                    case_id=case.case_id,
                    fixture_id=case.fixture_id,
                    scenario_id=case.scenario_id,
                    family=case.family,
                    domain_id=case.domain_id,
                    variant=case.variant,
                    mode=case.mode,
                    route=case.route,
                    registration_phase=case.registration_phase,
                    fault=case.fault,
                    fixture_sha256=case.fixture_sha256,
                    seed_sha256=case.seed_sha256,
                    plan_sha256=case.plan_sha256,
                    status=CellExecutionStatus.FAILED,
                    database_relpath=db_relpath,
                    database_sha256=db_sha256,
                    database_size_bytes=db_size,
                    logical_state_sha256=failed_logical_sha256,
                    database_sidecars=sidecars,
                    error=CellFailureRecord(
                        exception_type=type(error).__name__,
                        message=str(error),
                    ),
                )
            )
            if fail_fast:
                aborted_early = len(cells) < len(run_spec.cases)
                break

    manifest = _build_manifest(run_spec, cells, aborted_early=aborted_early)
    provenance = RunProvenance(
        provenance_version="v1",
        run_id=run_spec.run_id,
        schedule_sha256=run_spec.schedule_sha256,
        outcomes_sha256=manifest.outcomes_sha256,
        purpose=purpose,
        manifest_status=manifest_status,
        summative_freeze=summative_freeze,
        executed_at_utc=executed_at_utc,
        python_version=platform.python_version(),
        sqlite_version=sqlite3.sqlite_version,
        platform=platform.platform(),
        git_commit=git_commit,
        git_dirty=git_dirty,
        tracked_file_sha256=tracked_hashes,
    )

    _write_json_exclusive(run_manifest_path, manifest)
    _write_json_exclusive(provenance_path, provenance)

    return BatchExecutionResult(
        run_dir=run_dir,
        run_spec_path=run_spec_path,
        run_manifest_path=run_manifest_path,
        provenance_path=provenance_path,
        run_spec=run_spec,
        manifest=manifest,
        provenance=provenance,
    )


def _check_no_symlink_components(base_dir: Path, relpath: Path) -> Path:
    current = base_dir
    for part in relpath.parts:
        current = current / part
        if current.is_symlink():
            raise ExperimentalRunnerError(
                f"Refusing symlink inside run directory: {current}"
            )
    return current


def verify_batch_run(
    run_dir: str | Path,
    *,
    expected_baseline_sha256: str | None = None,
    expected_experimental_sha256: str | None = None,
    expected_outcomes_sha256: str | None = None,
) -> BatchVerificationSummary:
    """Verify persisted manifests and every cell database checksum read-only."""

    raw_dir = Path(run_dir).expanduser()
    if raw_dir.is_symlink():
        raise ExperimentalRunnerError(f"Refusing symlink run_dir: {raw_dir}")
    resolved_dir = raw_dir.resolve(strict=False)
    if not resolved_dir.is_dir():
        raise ExperimentalRunnerError(f"Run directory not found: {resolved_dir}")

    run_spec_path = _check_no_symlink_components(resolved_dir, Path(RUN_SPEC_FILENAME))
    run_manifest_path = _check_no_symlink_components(
        resolved_dir,
        Path(RUN_MANIFEST_FILENAME),
    )
    provenance_path = _check_no_symlink_components(
        resolved_dir,
        Path(PROVENANCE_FILENAME),
    )

    for artifact in (run_spec_path, run_manifest_path, provenance_path):
        if not artifact.is_file():
            raise ExperimentalRunnerError(f"Missing required run artifact: {artifact}")

    try:
        run_spec = HarnessRunSpec.model_validate_json(
            run_spec_path.read_text(encoding="utf-8")
        )
        manifest = BatchRunManifest.model_validate_json(
            run_manifest_path.read_text(encoding="utf-8")
        )
        provenance = RunProvenance.model_validate_json(
            provenance_path.read_text(encoding="utf-8")
        )
    except Exception as error:
        raise ExperimentalRunnerError(
            f"Run artifact failed contract validation in {resolved_dir}: {error}"
        ) from error

    if (
        run_spec.run_id != manifest.run_id
        or run_spec.run_id != provenance.run_id
        or run_spec.schedule_sha256 != manifest.schedule_sha256
        or run_spec.schedule_sha256 != provenance.schedule_sha256
        or manifest.outcomes_sha256 != provenance.outcomes_sha256
    ):
        raise ExperimentalRunnerError(
            f"Cross-artifact identifier/digest mismatch in {resolved_dir}"
        )

    if (
        run_spec.baseline_manifest_sha256 != manifest.baseline_manifest_sha256
        or run_spec.experimental_manifest_sha256 != manifest.experimental_manifest_sha256
    ):
        raise ExperimentalRunnerError(
            f"Manifest baseline/experimental digest mismatch in {resolved_dir}"
        )

    if (
        expected_baseline_sha256 is not None
        and manifest.baseline_manifest_sha256 != expected_baseline_sha256
    ):
        raise ExperimentalRunnerError("Baseline manifest SHA-256 mismatch.")

    if (
        expected_experimental_sha256 is not None
        and manifest.experimental_manifest_sha256 != expected_experimental_sha256
    ):
        raise ExperimentalRunnerError("Experimental manifest SHA-256 mismatch.")

    if (
        expected_outcomes_sha256 is not None
        and manifest.outcomes_sha256 != expected_outcomes_sha256
    ):
        raise ExperimentalRunnerError("Run outcomes SHA-256 mismatch.")

    if manifest.scheduled_count != len(run_spec.cases):
        raise ExperimentalRunnerError(
            "Manifest scheduled_count does not match run_spec.cases."
        )

    expected_cases = run_spec.cases[: len(manifest.cells)]
    for case, cell in zip(expected_cases, manifest.cells, strict=True):
        expected_identity = (
            case.case_id,
            case.fixture_id,
            case.scenario_id,
            case.family,
            case.domain_id,
            case.variant,
            case.mode,
            case.route,
            case.registration_phase,
            case.fault,
            case.fixture_sha256,
            case.seed_sha256,
            case.plan_sha256,
        )
        actual_identity = (
            cell.case_id,
            cell.fixture_id,
            cell.scenario_id,
            cell.family,
            cell.domain_id,
            cell.variant,
            cell.mode,
            cell.route,
            cell.registration_phase,
            cell.fault,
            cell.fixture_sha256,
            cell.seed_sha256,
            cell.plan_sha256,
        )
        if actual_identity != expected_identity:
            raise ExperimentalRunnerError(
                f"Cell identity mismatch against run_spec for {cell.case_id}"
            )

    verified_dbs = 0
    for cell in manifest.cells:
        if cell.database_relpath is None:
            continue
        raw_rel = Path(cell.database_relpath)
        db_path = _check_no_symlink_components(resolved_dir, raw_rel)
        resolved_db = db_path.resolve(strict=False)
        if not resolved_db.is_relative_to(resolved_dir):
            raise ExperimentalRunnerError(
                f"Cell database path escapes run directory: {cell.database_relpath}"
            )
        if not resolved_db.is_file():
            raise ExperimentalRunnerError(
                f"Cell database missing for {cell.case_id}: {resolved_db}"
            )
        actual_size = resolved_db.stat().st_size
        if actual_size != cell.database_size_bytes:
            raise ExperimentalRunnerError(
                f"Cell database size mismatch for {cell.case_id}: "
                f"expected {cell.database_size_bytes}, got {actual_size}"
            )
        actual_sha256 = _sha256_file(resolved_db)
        if actual_sha256 != cell.database_sha256:
            raise ExperimentalRunnerError(
                f"Cell database SHA-256 mismatch for {cell.case_id}: "
                f"expected {cell.database_sha256}, got {actual_sha256}"
            )
        if cell.logical_state_sha256 is not None:
            try:
                actual_logical_sha256 = _compute_logical_state_sha256(resolved_db)
            except sqlite3.Error as error:
                raise ExperimentalRunnerError(
                    f"Failed to read cell database logical dump for "
                    f"{cell.case_id}: {error}"
                ) from error
            if actual_logical_sha256 != cell.logical_state_sha256:
                raise ExperimentalRunnerError(
                    f"Cell logical state SHA-256 mismatch for {cell.case_id}: "
                    f"expected {cell.logical_state_sha256}, got {actual_logical_sha256}"
                )
        verified_dbs += 1

    return BatchVerificationSummary(
        run_id=manifest.run_id,
        run_dir=str(resolved_dir),
        schedule_sha256=manifest.schedule_sha256,
        outcomes_sha256=manifest.outcomes_sha256,
        run_manifest_sha256=_sha256_file(run_manifest_path),
        scheduled_count=manifest.scheduled_count,
        executed_count=manifest.executed_count,
        failed_count=manifest.failed_count,
        aborted_early=manifest.aborted_early,
        verified_database_count=verified_dbs,
        purpose=provenance.purpose,
        manifest_status=provenance.manifest_status,
        summative_freeze=provenance.summative_freeze,
    )


__all__ = [
    "BASELINE_MANIFEST_RELPATH",
    "BatchCellRecord",
    "BatchExecutionResult",
    "BatchPlanSummary",
    "BatchRunManifest",
    "BatchVerificationSummary",
    "CellExecutionStatus",
    "CellFailureRecord",
    "ExperimentalRunnerError",
    "PROVENANCE_FILENAME",
    "PlannedBatch",
    "RUN_MANIFEST_FILENAME",
    "RUN_SPEC_FILENAME",
    "RunProvenance",
    "RunPurpose",
    "TRACKED_CONFIG_FILES",
    "execute_batch",
    "plan_batch",
    "verify_batch_run",
]
