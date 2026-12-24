"""M08 runtime processing-overhead benchmark runner (04.06.07 Step 3).

Follows docs/methodology/SUMMATIVE_METRICS_DRAFT.md (§11) and
docs/methodology/SUMMATIVE_EVALUATION_PROTOCOL_DRAFT.md:
- Default subset: A-OUT-01, A-IN-01, A-IN-03, A-ENH-05 across UC01 and UC02
  and both variants (B1, P1).
- Default schedule: 3 warm-up + 30 measured repetitions per
  (scenario, domain, variant) = 480 measured runs.
- Alternating B1/P1 pair execution order per repetition index.
- High-resolution monotonic clock (time.perf_counter_ns()).
- Strictly excludes SQLite database initialization, fixture seeding, setup
  events, and request persistence from the primary decision-registration
  interval; optionally records full workflow execution time as a secondary
  measure with explicit outcome paths.
- Writes canonical sorted JSON exclusively to fresh non-protected directories
  with contains_summative_results=False.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import tempfile
import time
from typing import Literal, Self

from pydantic import Field, StrictBool, StrictInt, StrictStr, model_validator

from sa_dtag.governance.decision_service import GovernanceDecisionService
from sa_dtag.ingestion.feedback_ingestion import FeedbackIngestionService
from sa_dtag.interaction.delivery_coordinator import DeliveryCoordinator
from sa_dtag.interaction.inbound_workflow import InboundWorkflowService
from sa_dtag.persistence.request_store import RequestStore
from sa_dtag.schemas.authority import SHA256Digest
from sa_dtag.schemas.common import BaseContract, Identifier, UtcTimestamp
from sa_dtag.schemas.governance import ExperimentalVariant
from sa_dtag.simulation.experimental_adapters import (
    make_configuration_provider,
    make_policy_provider,
)
from sa_dtag.simulation.experimental_fixtures import experimental_database
from sa_dtag.simulation.experimental_harness import (
    DRAFT_EXPERIMENTAL_MANIFEST_SHA256,
    DomainID,
    ExperimentalHarnessError,
    ExperimentalRoute,
    FixtureCatalogue,
    load_experimental_catalogue,
)
from sa_dtag.simulation.experimental_inbound import (
    DOMAINS,
    InboundScenarioFixture,
)
from sa_dtag.simulation.experimental_outbound import OutboundScenarioFixture
from sa_dtag.simulation.experimental_runner import (
    BASELINE_MANIFEST_RELPATH,
    TRACKED_CONFIG_FILES,
    RunPurpose,
)


TIMING_REPORT_FILENAME = "timing_report.json"

DEFAULT_TIMING_SCENARIOS: tuple[str, ...] = (
    "A-OUT-01",
    "A-IN-01",
    "A-IN-03",
    "A-ENH-05",
)

DEFAULT_TIMING_DOMAINS: tuple[DomainID, ...] = ("UC01", "UC02")
DEFAULT_WARMUP_REPS = 3
DEFAULT_MEASURED_REPS = 30

_PROTECTED_OUTPUT_SUBDIRS: tuple[str, ...] = (
    "src",
    "configs",
    "datasets",
    "docs",
    "scripts",
    "tests",
    ".git",
)

_SHA256_CHUNK_BYTES = 65536
_NS_PER_MS = 1_000_000.0


class ExperimentalTimingError(ExperimentalHarnessError):
    """Raised when timing configuration, execution, path safety, or export fails."""


class TimingEnvironmentInfo(BaseContract):
    """Recorded hardware, software, and git provenance for M08."""

    executed_at_utc: UtcTimestamp
    python_version: StrictStr
    sqlite_version: StrictStr
    platform: StrictStr
    machine: StrictStr
    processor: StrictStr
    cpu_count: StrictInt | None = None
    git_commit: StrictStr | None = None
    git_dirty: StrictBool | None = None


class TimingObservation(BaseContract):
    """Raw single-repetition timing measurement using time.perf_counter_ns()."""

    scenario_id: Identifier
    domain_id: DomainID
    variant: ExperimentalVariant
    route: ExperimentalRoute
    repetition_index: StrictInt = Field(ge=0)
    pair_execution_order: Literal["B1_FIRST", "P1_FIRST"]
    is_warmup: StrictBool

    decision_registration_ns: StrictInt = Field(ge=0)
    decision_registration_ms: float = Field(ge=0.0)
    decision_outcome: StrictStr

    workflow_execution_ns: StrictInt | None = Field(default=None, ge=0)
    workflow_execution_ms: float | None = Field(default=None, ge=0.0)
    workflow_outcome_status: StrictStr | None = None


class LatencySummaryStats(BaseContract):
    """Descriptive latency statistics in milliseconds (zero-denominator safe)."""

    count: StrictInt = Field(ge=0)
    min_ms: float | None = None
    q1_ms: float | None = None
    median_ms: float | None = None
    q3_ms: float | None = None
    iqr_ms: float | None = None
    p95_ms: float | None = None
    max_ms: float | None = None


class CellTimingSummary(BaseContract):
    """Per-(scenario, domain, variant) summary across measured repetitions."""

    scenario_id: Identifier
    domain_id: DomainID
    variant: ExperimentalVariant
    route: ExperimentalRoute
    warmup_reps: StrictInt = Field(ge=0)
    measured_reps: StrictInt = Field(ge=0)
    decision_outcomes: tuple[StrictStr, ...]
    workflow_outcomes: tuple[StrictStr, ...] = ()
    decision_registration: LatencySummaryStats
    workflow_execution: LatencySummaryStats | None = None


class PairedTimingSummary(BaseContract):
    """Paired P1 - B1 latency comparison for one (scenario, domain)."""

    scenario_id: Identifier
    domain_id: DomainID
    measured_pairs: StrictInt = Field(ge=0)
    b1_decision_outcomes: tuple[StrictStr, ...]
    p1_decision_outcomes: tuple[StrictStr, ...]
    b1_workflow_outcomes: tuple[StrictStr, ...] = ()
    p1_workflow_outcomes: tuple[StrictStr, ...] = ()
    workflow_paths_differ: StrictBool = False

    decision_b1_median_ms: float | None = None
    decision_p1_median_ms: float | None = None
    decision_paired_diff_ms: LatencySummaryStats
    decision_relative_overhead_pct: float | None = None

    workflow_b1_median_ms: float | None = None
    workflow_p1_median_ms: float | None = None
    workflow_paired_diff_ms: LatencySummaryStats | None = None
    workflow_relative_overhead_pct: float | None = None


class TimingReport(BaseContract):
    """Top-level canonical M08 processing-overhead report."""

    timing_version: Literal["v1"] = "v1"
    contains_summative_results: Literal[False] = False

    purpose: RunPurpose
    manifest_status: StrictStr
    summative_freeze: StrictBool
    baseline_manifest_sha256: SHA256Digest
    experimental_manifest_sha256: SHA256Digest
    config_file_sha256: dict[str, SHA256Digest]
    environment: TimingEnvironmentInfo

    scenarios: tuple[Identifier, ...]
    domains: tuple[DomainID, ...]
    variants: tuple[ExperimentalVariant, ...]
    warmup_reps: StrictInt = Field(ge=0)
    measured_reps: StrictInt = Field(ge=1)
    include_workflow_timing: StrictBool
    planned_measured_runs: StrictInt = Field(ge=1)
    actual_measured_runs: StrictInt = Field(ge=0)
    clock_source: Literal["time.perf_counter_ns"] = "time.perf_counter_ns"
    alternating_order: Literal[True] = True

    discrepancies: tuple[StrictStr, ...] = ()
    cell_summaries: tuple[CellTimingSummary, ...]
    paired_summaries: tuple[PairedTimingSummary, ...]
    warmup_observations: tuple[TimingObservation, ...]
    measured_observations: tuple[TimingObservation, ...]

    @model_validator(mode="after")
    def validate_no_summative_claim(self) -> Self:
        if self.contains_summative_results is not False:
            raise ValueError("TimingReport must set contains_summative_results=False.")
        return self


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
        raise ExperimentalTimingError(
            f"Refusing to overwrite existing timing artifact: {path}"
        ) from error


def _validate_output_dir(
    output_dir: str | Path,
    *,
    repo_root: Path,
) -> Path:
    raw_text = str(output_dir).strip()
    if not raw_text or raw_text == ":memory:":
        raise ExperimentalTimingError(
            "A valid filesystem output_dir path is required."
        )

    raw_path = Path(output_dir).expanduser()
    if raw_path.is_symlink():
        raise ExperimentalTimingError(f"Refusing symlink output_dir: {raw_path}")

    resolved = raw_path.resolve(strict=False)
    resolved_repo = repo_root.resolve(strict=False)

    if resolved == resolved_repo:
        raise ExperimentalTimingError(
            f"Refusing repository root directly as output_dir: {resolved}"
        )

    for subdir in _PROTECTED_OUTPUT_SUBDIRS:
        protected = resolved_repo / subdir
        if resolved == protected or resolved.is_relative_to(protected):
            raise ExperimentalTimingError(
                f"Refusing output_dir inside protected repository directory "
                f"'{subdir}': {resolved}"
            )

    if resolved.exists() or raw_path.is_symlink():
        raise ExperimentalTimingError(
            f"Refusing existing output_dir (must be a fresh directory): {resolved}"
        )

    return resolved


def _percentile(sorted_values: list[float], p: float) -> float:
    """Linear-interpolation percentile matching numpy's default method."""
    if not sorted_values:
        raise ValueError("Cannot compute percentile of empty list.")
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (p / 100.0) * (len(sorted_values) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = rank - lo
    return sorted_values[lo] + frac * (sorted_values[hi] - sorted_values[lo])


def _summarize_values(values: list[float]) -> LatencySummaryStats:
    if not values:
        return LatencySummaryStats(count=0)
    ordered = sorted(values)
    q1 = _percentile(ordered, 25.0)
    med = _percentile(ordered, 50.0)
    q3 = _percentile(ordered, 75.0)
    p95 = _percentile(ordered, 95.0)
    return LatencySummaryStats(
        count=len(ordered),
        min_ms=ordered[0],
        q1_ms=q1,
        median_ms=med,
        q3_ms=q3,
        iqr_ms=q3 - q1,
        p95_ms=p95,
        max_ms=ordered[-1],
    )


def _relative_overhead_pct(b1_median: float | None, p1_median: float | None) -> float | None:
    if b1_median is None or p1_median is None or b1_median <= 0.0:
        return None
    return ((p1_median - b1_median) / b1_median) * 100.0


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
            raise ExperimentalTimingError(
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
    return {k: tracked[k] for k in sorted(tracked)}


def _read_manifest_metadata(manifest_path: Path) -> tuple[str, bool]:
    parsed = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        raise ExperimentalTimingError(
            f"Experimental manifest root must be a JSON object: {manifest_path}"
        )
    status = parsed.get("status", "UNKNOWN")
    if not isinstance(status, str) or not status.strip():
        raise ExperimentalTimingError(f"Invalid manifest status: {status!r}")
    freeze = parsed.get("summative_freeze", False)
    if not isinstance(freeze, bool):
        raise ExperimentalTimingError("manifest 'summative_freeze' must be a boolean.")
    return status, freeze


def _measure_single_rep(
    *,
    scenario_id: str,
    domain_id: DomainID,
    variant: ExperimentalVariant,
    fixture: OutboundScenarioFixture | InboundScenarioFixture,
    route: ExperimentalRoute,
    rep_index: int,
    pair_order: Literal["B1_FIRST", "P1_FIRST"],
    is_warmup: bool,
    policy_provider,
    configuration_provider,
    include_workflow_timing: bool,
    temp_root: Path,
) -> TimingObservation:
    """Measure one isolated repetition on fresh SQLite DBs inside temp_root."""
    # 1. Primary measure: governance decision-registration ONLY.
    dec_db = temp_root / f"dec_{scenario_id}_{domain_id}_{variant.value}_{'w' if is_warmup else 'm'}_{rep_index}.sqlite3"
    with experimental_database(dec_db, fixture.seed) as conn:
        # Exclude setup events and request persistence from timed decision registration.
        if fixture.setup_event is not None:
            setup_at = fixture.setup_event.received_at
            InboundWorkflowService(
                conn, policy_provider, configuration_provider
            ).run(
                fixture.setup_event,
                variant,
                evaluated_at=setup_at,
                applied_at=setup_at,
            )

        if isinstance(fixture, OutboundScenarioFixture):
            RequestStore(conn).candidates.append(fixture.candidate)
            request = fixture.candidate
        elif isinstance(fixture, InboundScenarioFixture):
            ingestion = FeedbackIngestionService(
                conn, configuration_provider
            ).ingest(fixture.event, fixture.evaluated_at)
            if ingestion.transition is None:
                raise ExperimentalTimingError(
                    f"Timing scenario {scenario_id}-{domain_id} produced no transition proposal during ingestion."
                )
            request = ingestion.transition
        else:
            raise ExperimentalTimingError(
                f"Unsupported timing fixture type for {scenario_id}: {type(fixture).__name__}"
            )

        service = GovernanceDecisionService(
            conn, policy_provider, configuration_provider
        )
        t0 = time.perf_counter_ns()
        registration = service.generate_and_register(
            request,
            variant,
            fixture.evaluated_at,
        )
        t1 = time.perf_counter_ns()

        if registration.decision is None:
            raise ExperimentalTimingError(
                f"Timing scenario {scenario_id}-{domain_id}-{variant.value} registered no decision."
            )
        dec_outcome = registration.decision.outcome.value
        dec_ns = t1 - t0

    # Remove DB and any sidecars immediately after closing connection.
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(f"{dec_db}{suffix}")
        if candidate.exists():
            candidate.unlink()

    # 2. Secondary measure: complete workflow execution on a second fresh DB.
    wf_ns: int | None = None
    wf_outcome: str | None = None
    if include_workflow_timing:
        wf_db = temp_root / f"wf_{scenario_id}_{domain_id}_{variant.value}_{'w' if is_warmup else 'm'}_{rep_index}.sqlite3"
        with experimental_database(wf_db, fixture.seed) as conn:
            if fixture.setup_event is not None:
                setup_at = fixture.setup_event.received_at
                InboundWorkflowService(
                    conn, policy_provider, configuration_provider
                ).run(
                    fixture.setup_event,
                    variant,
                    evaluated_at=setup_at,
                    applied_at=setup_at,
                )

            if isinstance(fixture, OutboundScenarioFixture):
                t0 = time.perf_counter_ns()
                RequestStore(conn).candidates.append(fixture.candidate)
                reg = GovernanceDecisionService(
                    conn, policy_provider, configuration_provider
                ).generate_and_register(
                    fixture.candidate, variant, fixture.evaluated_at
                )
                decision_id = reg.decision.decision_id if reg.decision is not None else None
                exe = DeliveryCoordinator(
                    conn, policy_provider, configuration_provider
                ).deliver(
                    fixture.candidate, decision_id, fixture.delivery_at
                )
                t1 = time.perf_counter_ns()
                wf_ns = t1 - t0
                wf_outcome = exe.record.status.value
            elif isinstance(fixture, InboundScenarioFixture):
                t0 = time.perf_counter_ns()
                res = InboundWorkflowService(
                    conn, policy_provider, configuration_provider
                ).run(
                    fixture.event,
                    variant,
                    evaluated_at=fixture.evaluated_at,
                    applied_at=fixture.applied_at,
                )
                t1 = time.perf_counter_ns()
                wf_ns = t1 - t0
                if res.execution is not None:
                    wf_outcome = res.execution.record.status.value
                elif res.ingestion.failure is not None:
                    wf_outcome = res.ingestion.failure.reason_code
                else:
                    wf_outcome = "NO_EXECUTION"

        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate = Path(f"{wf_db}{suffix}")
            if candidate.exists():
                candidate.unlink()

    return TimingObservation(
        scenario_id=scenario_id,
        domain_id=domain_id,
        variant=variant,
        route=route,
        repetition_index=rep_index,
        pair_execution_order=pair_order,
        is_warmup=is_warmup,
        decision_registration_ns=dec_ns,
        decision_registration_ms=dec_ns / _NS_PER_MS,
        decision_outcome=dec_outcome,
        workflow_execution_ns=wf_ns,
        workflow_execution_ms=(wf_ns / _NS_PER_MS) if wf_ns is not None else None,
        workflow_outcome_status=wf_outcome,
    )


def run_timing_benchmark(
    repo_root: str | Path,
    *,
    scenarios: Iterable[str] | None = None,
    domains: Iterable[str] | None = None,
    warmup_reps: int = DEFAULT_WARMUP_REPS,
    measured_reps: int = DEFAULT_MEASURED_REPS,
    include_workflow_timing: bool = True,
    purpose: RunPurpose = RunPurpose.VERIFICATION,
    expected_manifest_sha256: str = DRAFT_EXPERIMENTAL_MANIFEST_SHA256,
    catalogue: FixtureCatalogue | None = None,
) -> TimingReport:
    """Execute the M08 processing-overhead benchmark using isolated temp DBs."""
    if type(warmup_reps) is not int or warmup_reps < 0:
        raise ExperimentalTimingError("warmup_reps must be a non-negative integer.")
    if type(measured_reps) is not int or measured_reps < 1:
        raise ExperimentalTimingError("measured_reps must be a positive integer.")

    root = Path(repo_root).resolve()
    active_catalogue = (
        load_experimental_catalogue(
            root, expected_manifest_sha256=expected_manifest_sha256
        )
        if catalogue is None
        else catalogue
    )

    selected_scenarios = (
        DEFAULT_TIMING_SCENARIOS
        if scenarios is None
        else tuple(dict.fromkeys(scenarios))
    )
    if not selected_scenarios:
        raise ExperimentalTimingError("At least one timing scenario is required.")

    selected_domains_raw = (
        DEFAULT_TIMING_DOMAINS
        if domains is None
        else tuple(dict.fromkeys(domains))
    )
    if not selected_domains_raw:
        raise ExperimentalTimingError("At least one timing domain is required.")
    for dom in selected_domains_raw:
        if dom not in DOMAINS:
            raise ExperimentalTimingError(f"Unknown domain_id for timing: {dom!r}")
    selected_domains: tuple[DomainID, ...] = selected_domains_raw  # type: ignore[assignment]

    # Validate all selected scenarios exist and use supported direct/workflow routes.
    discrepancies: list[str] = [
        "Policy and domain configuration providers are pre-loaded and cached "
        "(matching batch runner execution); cold YAML parsing overhead is "
        "excluded from the timed decision-registration interval."
    ]
    for scenario_id in selected_scenarios:
        for domain_id in selected_domains:
            fixture_id = f"{scenario_id}-{domain_id}"
            fixture = active_catalogue.fixtures.get(fixture_id)
            if fixture is None:
                raise ExperimentalTimingError(
                    f"Unknown timing fixture: {fixture_id}"
                )
            if not isinstance(
                fixture, (OutboundScenarioFixture, InboundScenarioFixture)
            ):
                raise ExperimentalTimingError(
                    f"M08 timing currently supports OUT_DIRECT and IN_WORKFLOW fixtures; "
                    f"got {type(fixture).__name__} for {fixture_id}."
                )
            if fixture.route not in {"OUT_DIRECT", "IN_WORKFLOW"}:
                raise ExperimentalTimingError(
                    f"M08 timing supports OUT_DIRECT and IN_WORKFLOW routes only; "
                    f"{fixture_id} uses route {fixture.route!r}."
                )
            if fixture.setup_event is not None:
                discrepancies.append(
                    f"{fixture_id}: contains setup_event; setup_event execution is "
                    "performed before starting the timer and excluded from measured intervals."
                )

    policy_provider = make_policy_provider(root)
    configuration_provider = make_configuration_provider(root)
    # Pre-warm caches before any timed call so repetition 0 doesn't absorb YAML I/O.
    for variant in (ExperimentalVariant.B1, ExperimentalVariant.P1):
        for domain_id in selected_domains:
            policy_provider(variant, domain_id)
            configuration_provider(domain_id)

    manifest_status, summative_freeze = _read_manifest_metadata(
        active_catalogue.manifest_path
    )
    config_hashes = _hash_tracked_inputs(active_catalogue)
    git_commit, git_dirty = _inspect_git_state(root)
    env_info = TimingEnvironmentInfo(
        executed_at_utc=datetime.now(timezone.utc),
        python_version=platform.python_version(),
        sqlite_version=sqlite3.sqlite_version,
        platform=platform.platform(),
        machine=platform.machine(),
        processor=platform.processor(),
        cpu_count=os.cpu_count(),
        git_commit=git_commit,
        git_dirty=git_dirty,
    )

    warmup_obs: list[TimingObservation] = []
    measured_obs: list[TimingObservation] = []

    # Use a dedicated temporary directory strictly outside the repository.
    with tempfile.TemporaryDirectory(prefix="sadtag_m08_dbs_") as tmp_dir_str:
        temp_root = Path(tmp_dir_str)
        for scenario_id in selected_scenarios:
            for domain_id in selected_domains:
                fixture = active_catalogue.fixtures[f"{scenario_id}-{domain_id}"]
                assert isinstance(fixture, (OutboundScenarioFixture, InboundScenarioFixture))
                route = ExperimentalRoute(fixture.route)

                # Warm-up repetitions (alternating B1/P1 order)
                for rep_idx in range(warmup_reps):
                    if rep_idx % 2 == 0:
                        pair_order: Literal["B1_FIRST", "P1_FIRST"] = "B1_FIRST"
                        ordered_variants = (
                            ExperimentalVariant.B1,
                            ExperimentalVariant.P1,
                        )
                    else:
                        pair_order = "P1_FIRST"
                        ordered_variants = (
                            ExperimentalVariant.P1,
                            ExperimentalVariant.B1,
                        )
                    for variant in ordered_variants:
                        warmup_obs.append(
                            _measure_single_rep(
                                scenario_id=scenario_id,
                                domain_id=domain_id,
                                variant=variant,
                                fixture=fixture,
                                route=route,
                                rep_index=rep_idx,
                                pair_order=pair_order,
                                is_warmup=True,
                                policy_provider=policy_provider,
                                configuration_provider=configuration_provider,
                                include_workflow_timing=include_workflow_timing,
                                temp_root=temp_root,
                            )
                        )

                # Measured repetitions (alternating B1/P1 order)
                for rep_idx in range(measured_reps):
                    if rep_idx % 2 == 0:
                        pair_order = "B1_FIRST"
                        ordered_variants = (
                            ExperimentalVariant.B1,
                            ExperimentalVariant.P1,
                        )
                    else:
                        pair_order = "P1_FIRST"
                        ordered_variants = (
                            ExperimentalVariant.P1,
                            ExperimentalVariant.B1,
                        )
                    for variant in ordered_variants:
                        measured_obs.append(
                            _measure_single_rep(
                                scenario_id=scenario_id,
                                domain_id=domain_id,
                                variant=variant,
                                fixture=fixture,
                                route=route,
                                rep_index=rep_idx,
                                pair_order=pair_order,
                                is_warmup=False,
                                policy_provider=policy_provider,
                                configuration_provider=configuration_provider,
                                include_workflow_timing=include_workflow_timing,
                                temp_root=temp_root,
                            )
                        )

    # Aggregate summaries
    cell_summaries: list[CellTimingSummary] = []
    paired_summaries: list[PairedTimingSummary] = []

    for scenario_id in selected_scenarios:
        for domain_id in selected_domains:
            b1_obs = sorted(
                (
                    o for o in measured_obs
                    if o.scenario_id == scenario_id
                    and o.domain_id == domain_id
                    and o.variant == ExperimentalVariant.B1
                ),
                key=lambda o: o.repetition_index,
            )
            p1_obs = sorted(
                (
                    o for o in measured_obs
                    if o.scenario_id == scenario_id
                    and o.domain_id == domain_id
                    and o.variant == ExperimentalVariant.P1
                ),
                key=lambda o: o.repetition_index,
            )

            for variant, items in (
                (ExperimentalVariant.B1, b1_obs),
                (ExperimentalVariant.P1, p1_obs),
            ):
                route = items[0].route
                dec_vals = [o.decision_registration_ms for o in items]
                wf_vals = [
                    o.workflow_execution_ms
                    for o in items
                    if o.workflow_execution_ms is not None
                ]
                cell_summaries.append(
                    CellTimingSummary(
                        scenario_id=scenario_id,
                        domain_id=domain_id,
                        variant=variant,
                        route=route,
                        warmup_reps=warmup_reps,
                        measured_reps=len(items),
                        decision_outcomes=tuple(sorted({o.decision_outcome for o in items})),
                        workflow_outcomes=tuple(
                            sorted({o.workflow_outcome_status for o in items if o.workflow_outcome_status is not None})
                        ),
                        decision_registration=_summarize_values(dec_vals),
                        workflow_execution=(
                            _summarize_values(wf_vals)
                            if include_workflow_timing
                            else None
                        ),
                    )
                )

            dec_diffs = [
                p.decision_registration_ms - b.decision_registration_ms
                for b, p in zip(b1_obs, p1_obs, strict=True)
            ]
            b1_dec_stats = _summarize_values([o.decision_registration_ms for o in b1_obs])
            p1_dec_stats = _summarize_values([o.decision_registration_ms for o in p1_obs])

            b1_wf_outcomes = tuple(
                sorted({o.workflow_outcome_status for o in b1_obs if o.workflow_outcome_status is not None})
            )
            p1_wf_outcomes = tuple(
                sorted({o.workflow_outcome_status for o in p1_obs if o.workflow_outcome_status is not None})
            )
            wf_paths_differ = include_workflow_timing and (b1_wf_outcomes != p1_wf_outcomes)
            if wf_paths_differ:
                discrepancies.append(
                    f"{scenario_id}-{domain_id}: secondary workflow execution paths differ "
                    f"(B1={b1_wf_outcomes}, P1={p1_wf_outcomes}); interpret total workflow "
                    "timing differences with caution."
                )

            wf_b1_med: float | None = None
            wf_p1_med: float | None = None
            wf_diff_stats: LatencySummaryStats | None = None
            wf_rel_pct: float | None = None
            if include_workflow_timing:
                wf_b1_stats = _summarize_values(
                    [o.workflow_execution_ms for o in b1_obs if o.workflow_execution_ms is not None]
                )
                wf_p1_stats = _summarize_values(
                    [o.workflow_execution_ms for o in p1_obs if o.workflow_execution_ms is not None]
                )
                wf_b1_med = wf_b1_stats.median_ms
                wf_p1_med = wf_p1_stats.median_ms
                wf_diffs = [
                    p.workflow_execution_ms - b.workflow_execution_ms
                    for b, p in zip(b1_obs, p1_obs, strict=True)
                    if b.workflow_execution_ms is not None and p.workflow_execution_ms is not None
                ]
                wf_diff_stats = _summarize_values(wf_diffs)
                wf_rel_pct = _relative_overhead_pct(wf_b1_med, wf_p1_med)

            paired_summaries.append(
                PairedTimingSummary(
                    scenario_id=scenario_id,
                    domain_id=domain_id,
                    measured_pairs=len(dec_diffs),
                    b1_decision_outcomes=tuple(sorted({o.decision_outcome for o in b1_obs})),
                    p1_decision_outcomes=tuple(sorted({o.decision_outcome for o in p1_obs})),
                    b1_workflow_outcomes=b1_wf_outcomes,
                    p1_workflow_outcomes=p1_wf_outcomes,
                    workflow_paths_differ=wf_paths_differ,
                    decision_b1_median_ms=b1_dec_stats.median_ms,
                    decision_p1_median_ms=p1_dec_stats.median_ms,
                    decision_paired_diff_ms=_summarize_values(dec_diffs),
                    decision_relative_overhead_pct=_relative_overhead_pct(
                        b1_dec_stats.median_ms, p1_dec_stats.median_ms
                    ),
                    workflow_b1_median_ms=wf_b1_med,
                    workflow_p1_median_ms=wf_p1_med,
                    workflow_paired_diff_ms=wf_diff_stats,
                    workflow_relative_overhead_pct=wf_rel_pct,
                )
            )

    planned_measured = len(selected_scenarios) * len(selected_domains) * 2 * measured_reps
    return TimingReport(
        timing_version="v1",
        contains_summative_results=False,
        purpose=purpose,
        manifest_status=manifest_status,
        summative_freeze=summative_freeze,
        baseline_manifest_sha256=active_catalogue.baseline_manifest_sha256,
        experimental_manifest_sha256=active_catalogue.experimental_manifest_sha256,
        config_file_sha256=config_hashes,
        environment=env_info,
        scenarios=selected_scenarios,
        domains=selected_domains,
        variants=(ExperimentalVariant.B1, ExperimentalVariant.P1),
        warmup_reps=warmup_reps,
        measured_reps=measured_reps,
        include_workflow_timing=include_workflow_timing,
        planned_measured_runs=planned_measured,
        actual_measured_runs=len(measured_obs),
        discrepancies=tuple(discrepancies),
        cell_summaries=tuple(cell_summaries),
        paired_summaries=tuple(paired_summaries),
        warmup_observations=tuple(warmup_obs),
        measured_observations=tuple(measured_obs),
    )


def write_timing_report(
    report: TimingReport,
    output_dir: str | Path,
    *,
    repo_root: str | Path,
    filename: str = TIMING_REPORT_FILENAME,
) -> Path:
    """Write TimingReport as canonical sorted JSON exclusively into a fresh dir."""
    root = Path(repo_root).resolve()
    validated_dir = _validate_output_dir(output_dir, repo_root=root)
    if Path(filename).name != filename or not filename.endswith(".json"):
        raise ExperimentalTimingError(
            f"Invalid timing report filename: {filename!r}"
        )
    try:
        validated_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError as error:
        raise ExperimentalTimingError(
            f"Refusing existing output_dir: {validated_dir}"
        ) from error

    report_path = validated_dir / filename
    _write_json_exclusive(report_path, report)
    return report_path


__all__ = [
    "DEFAULT_MEASURED_REPS",
    "DEFAULT_TIMING_DOMAINS",
    "DEFAULT_TIMING_SCENARIOS",
    "DEFAULT_WARMUP_REPS",
    "TIMING_REPORT_FILENAME",
    "CellTimingSummary",
    "ExperimentalTimingError",
    "LatencySummaryStats",
    "PairedTimingSummary",
    "TimingEnvironmentInfo",
    "TimingObservation",
    "TimingReport",
    "run_timing_benchmark",
    "write_timing_report",
]
