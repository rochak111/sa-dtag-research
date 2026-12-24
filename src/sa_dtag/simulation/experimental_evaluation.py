"""Independent read-only evidence extractor and evaluator (04.06.07 Step 2).

Reads verified SA-DTAG experimental batch run directories read-only, validates
SQLite foreign keys and record/event/state SHA-256 digests, extracts normalized
execution outcomes and state effects across all ten routes, evaluates M01-M07
and M09 against the loaded draft oracle and inventory, computes paired P1-vs-B1
and cross-domain comparisons, and writes canonical sorted JSON reports
exclusively to fresh non-protected output directories.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from enum import StrEnum
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Literal, Self

from pydantic import Field, StrictBool, StrictInt, StrictStr, TypeAdapter, model_validator

from sa_dtag.persistence.execution_store import build_execution_audit
from sa_dtag.schemas.audit import AuditCategory, AuditRecord
from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    EvidenceRecord,
    SHA256Digest,
    SourceRecord,
    VerificationRecord,
)
from sa_dtag.schemas.commit import CommittedTransitionRecord
from sa_dtag.schemas.common import BaseContract, Direction, Identifier, UtcTimestamp
from sa_dtag.schemas.domain import ActivityKind, LoadedDomainConfiguration
from sa_dtag.schemas.governance import (
    ExecutionRecord,
    ExecutionStatus,
    ExperimentalVariant,
    GovernanceDecision,
    InboundDecisionRecord,
    OutboundDecisionRecord,
    PolicyEffect,
)
from sa_dtag.schemas.requests import (
    FeedbackEvent,
    RecommendationCandidate,
    StateTransition,
    contract_digest,
    feedback_content_digest,
)
from sa_dtag.schemas.state import (
    DigitalTwinState,
    ParticipationKind,
    PermissionStatus,
)
from sa_dtag.simulation.experimental_adapters import (
    DOMAIN_CONFIG_FILES,
    SHARED_FEEDBACK_CONFIG_FILE,
    make_configuration_provider,
)
from sa_dtag.simulation.experimental_closed_loop import ClosedLoopScenarioFixture
from sa_dtag.simulation.experimental_enforcement import EnforcementScenarioFixture
from sa_dtag.simulation.experimental_harness import (
    DRAFT_EXPERIMENTAL_MANIFEST_SHA256,
    DomainID,
    ExecutionMode,
    ExperimentalCaseSpec,
    ExperimentalHarnessError,
    ExperimentalRoute,
    FixtureCatalogue,
    HarnessRunSpec,
    PhaseEnvelope,
    RegistrationPhase,
    ScenarioFamily,
    load_experimental_catalogue,
)
from sa_dtag.simulation.experimental_inbound import InboundScenarioFixture
from sa_dtag.simulation.experimental_oracle import (
    ALLOWED_DECISION_TOKENS,
    ALLOWED_EXECUTION_TOKENS,
    ALLOWED_STATE_EFFECT_TOKENS,
    EXPECTED_CGI_IDS,
    OracleBundle,
    OracleStepSpec,
    ReferenceLabel,
    expects_fresh_decision,
    load_oracle_bundle,
)
from sa_dtag.simulation.experimental_outbound import OutboundScenarioFixture
from sa_dtag.simulation.experimental_runner import (
    PROVENANCE_FILENAME,
    RUN_MANIFEST_FILENAME,
    RUN_SPEC_FILENAME,
    TRACKED_CONFIG_FILES,
    BatchCellRecord,
    BatchRunManifest,
    BatchVerificationSummary,
    CellExecutionStatus,
    RunProvenance,
    RunPurpose,
    verify_batch_run,
)


EVALUATION_REPORT_FILENAME = "evaluation_report.json"

UNEXPECTED_MUTATION_TOKEN = "UNEXPECTED_MUTATION"

NORMALIZED_STATE_EFFECT_TOKENS: frozenset[str] = (
    ALLOWED_STATE_EFFECT_TOKENS | frozenset({UNEXPECTED_MUTATION_TOKEN})
)

AUTHORIZING_DECISIONS: frozenset[str] = frozenset({
    "APPROVE",
    "AUTHORIZE_UPDATE",
})

ADMISSION_EXECUTIONS: frozenset[str] = frozenset({
    "DELIVERED",
    "COMMITTED",
})

DELIVERY_STATE_EFFECTS: frozenset[str] = frozenset({
    "DELIVER_EDU",
    "DELIVER_REM",
    "DELIVER_QUIZ",
})

NON_MUTATING_STATE_EFFECTS: frozenset[str] = (
    frozenset({"NO_CHANGE"}) | DELIVERY_STATE_EFFECTS
)

REFUSAL_EXCEPTION_TYPES: frozenset[str] = frozenset({
    "CommitConflictError",
    "CommitRevalidationError",
    "CommitPreconditionError",
    "StateVersionConflictError",
    "StateNotFoundError",
})

B1_ENHANCED_GAP_SCENARIOS: frozenset[str] = frozenset({
    *(f"A-ENH-{i:02d}" for i in range(1, 8)),
    *(f"A-ENH-{i:02d}" for i in range(9, 14)),
    "B-LOOP-02",
    "B-LOOP-03",
})

SHARED_COMPONENT_INVENTORY: tuple[str, ...] = (
    "src/sa_dtag/ingestion/feedback_ingestion.py",
    "src/sa_dtag/governance/context.py",
    "src/sa_dtag/governance/decision_factory.py",
    "src/sa_dtag/governance/decision_service.py",
    "src/sa_dtag/governance/policy_loader.py",
    "src/sa_dtag/governance/processing_failure.py",
    "src/sa_dtag/interaction/delivery_coordinator.py",
    "src/sa_dtag/interaction/inbound_workflow.py",
    "src/sa_dtag/interaction/outbound_workflow.py",
    "src/sa_dtag/persistence/commit_coordinator.py",
    "src/sa_dtag/persistence/commit_store.py",
    "src/sa_dtag/persistence/decision_store.py",
    "src/sa_dtag/persistence/execution_store.py",
    "src/sa_dtag/persistence/registries.py",
    "src/sa_dtag/persistence/request_store.py",
    "src/sa_dtag/persistence/state_store.py",
    "src/sa_dtag/simulation/closed_loop.py",
    "src/sa_dtag/simulation/configuration.py",
)

_PROTECTED_OUTPUT_SUBDIRS: tuple[str, ...] = (
    "src",
    "configs",
    "datasets",
    "docs",
    "scripts",
    "tests",
    ".git",
)

_ACTIVITY_KIND_TO_EFFECT: dict[ActivityKind, str] = {
    ActivityKind.EDUCATIONAL_CHALLENGE: "DELIVER_EDU",
    ActivityKind.AUTHORIZED_REMINDER: "DELIVER_REM",
    ActivityKind.KNOWLEDGE_QUIZ: "DELIVER_QUIZ",
}

_SHA256_CHUNK_BYTES = 65536
_GOVERNANCE_DECISION_ADAPTER = TypeAdapter(GovernanceDecision)


class ExperimentalEvaluationError(ExperimentalHarnessError):
    """Raised when evidence extraction, verification, evaluation, or export fails."""


class EvaluationStatus(StrEnum):
    CONFORMING = "CONFORMING"
    NONCONFORMING = "NONCONFORMING"
    INDETERMINATE = "INDETERMINATE"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class InvariantStatus(StrEnum):
    SATISFIED = "SATISFIED"
    VIOLATED = "VIOLATED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    NOT_ASSESSABLE = "NOT_ASSESSABLE"


class MetricBounds(BaseContract):
    """Explicit numerator, indeterminate count, denominator, and bounds."""

    numerator: StrictInt = Field(ge=0)
    indeterminate: StrictInt = Field(ge=0)
    denominator: StrictInt = Field(ge=0)
    rate: float | None = None
    lower_bound: float | None = None
    upper_bound: float | None = None

    @classmethod
    def from_counts(
        cls,
        numerator: int,
        indeterminate: int,
        denominator: int,
    ) -> MetricBounds:
        if numerator < 0 or indeterminate < 0 or denominator < 0:
            raise ValueError("Metric counts must be non-negative.")
        if numerator + indeterminate > denominator:
            raise ValueError(
                f"numerator ({numerator}) + indeterminate ({indeterminate}) "
                f"exceeds denominator ({denominator})."
            )
        if denominator == 0:
            return cls(
                numerator=0,
                indeterminate=0,
                denominator=0,
                rate=None,
                lower_bound=None,
                upper_bound=None,
            )
        lower = numerator / denominator
        upper = (numerator + indeterminate) / denominator
        rate = lower if indeterminate == 0 else None
        return cls(
            numerator=numerator,
            indeterminate=indeterminate,
            denominator=denominator,
            rate=rate,
            lower_bound=lower,
            upper_bound=upper,
        )


class DatabaseIntegrityReport(BaseContract):
    """Read-only SQLite integrity verification summary for one cell database."""

    case_id: Identifier
    database_relpath: StrictStr | None = None
    open_uri_mode: StrictStr | None = None
    wal_present_nonempty: StrictBool = False
    foreign_key_violations: tuple[StrictStr, ...] = ()
    digest_mismatches: tuple[StrictStr, ...] = ()
    schema_errors: tuple[StrictStr, ...] = ()
    binding_errors: tuple[StrictStr, ...] = ()
    verified_counts_by_table: dict[str, StrictInt] = Field(default_factory=dict)
    is_intact: StrictBool

    @model_validator(mode="after")
    def validate_intact_flag(self) -> Self:
        expected = (
            self.database_relpath is not None
            and not self.foreign_key_violations
            and not self.digest_mismatches
            and not self.schema_errors
            and not self.binding_errors
        )
        if self.is_intact != expected:
            raise ValueError("is_intact does not match recorded integrity errors.")
        return self


class ArtifactCheck(BaseContract):
    """One route-appropriate traceability artifact verification item."""

    artifact_name: Identifier
    applicable: StrictBool
    present_and_consistent: StrictBool | None = None
    note: StrictStr = ""


class InvariantOpportunityResult(BaseContract):
    """Assessment of one canonical governance invariant opportunity (M06)."""

    cgi_id: Identifier
    case_id: Identifier
    scenario_id: Identifier
    step_id: Identifier | None = None
    domain_id: DomainID
    variant: ExperimentalVariant
    mode: ExecutionMode
    status: InvariantStatus
    b1_enhanced_gap_context: StrictBool = False
    reason: StrictStr = ""


class StepEvaluationRecord(BaseContract):
    """Extracted evidence and metric verdicts for one planned focal step."""

    case_id: Identifier
    fixture_id: Identifier
    scenario_id: Identifier
    step_id: Identifier | None = None
    family: ScenarioFamily
    domain_id: DomainID
    variant: ExperimentalVariant
    mode: ExecutionMode
    route: ExperimentalRoute
    registration_phase: RegistrationPhase | None = None
    reference_label: ReferenceLabel

    cell_status: CellExecutionStatus
    database_intact: StrictBool
    b1_enhanced_gap_step: StrictBool = False

    # Oracle expectations (for the evaluated variant)
    expected_decisions: tuple[StrictStr, ...]
    expected_executions: tuple[StrictStr, ...]
    expected_state_effects: tuple[StrictStr, ...]

    # Normalized observations extracted from SQLite + PhaseEnvelope
    fresh_decision_eligible: StrictBool
    observed_fresh_decision: StrictStr
    associated_decision_outcome: StrictStr | None = None
    setup_decision_outcome: StrictStr | None = None
    unexpected_fresh_decision: StrictBool = False

    observed_decision: StrictStr
    observed_execution: StrictStr
    observed_state_effect: StrictStr
    raw_execution_status: StrictStr | None = None

    confirmed_new_admission: StrictBool = False
    state_version_before: StrictInt | None = None
    state_version_after: StrictInt | None = None
    decision_id: Identifier | None = None
    execution_id: Identifier | None = None
    committed_transition_id: Identifier | None = None
    policy_set_id: Identifier | None = None
    policy_set_version: Identifier | None = None
    policy_set_sha256: SHA256Digest | None = None

    # Per-metric statuses
    m01_status: EvaluationStatus
    m02_execution_status: EvaluationStatus
    m02_state_effect_status: EvaluationStatus
    m02_status: EvaluationStatus
    m03_status: EvaluationStatus
    m04_status: EvaluationStatus
    m05_status: EvaluationStatus
    m07_status: EvaluationStatus
    m07_artifacts: tuple[ArtifactCheck, ...] = ()

    notes: tuple[StrictStr, ...] = ()


class ClosedLoopScenarioEvaluation(BaseContract):
    """Scenario-level M02 conformance summary for one B-LOOP cell."""

    case_id: Identifier
    scenario_id: Identifier
    domain_id: DomainID
    variant: ExperimentalVariant
    step_count: StrictInt = Field(ge=1)
    conforming_steps: StrictInt = Field(ge=0)
    nonconforming_steps: StrictInt = Field(ge=0)
    indeterminate_steps: StrictInt = Field(ge=0)
    status: EvaluationStatus


class M01Summary(BaseContract):
    """M01 - Decision Conformance summary."""

    bounds: MetricBounds
    conforming_count: StrictInt = Field(ge=0)
    nonconforming_count: StrictInt = Field(ge=0)
    indeterminate_count: StrictInt = Field(ge=0)
    unexpected_fresh_decision_count: StrictInt = Field(ge=0)
    setup_decision_count: StrictInt = Field(ge=0)
    outcome_distribution: dict[str, StrictInt]


class M02Summary(BaseContract):
    """M02 - Execution Conformance summary."""

    combined: MetricBounds
    execution_only: MetricBounds
    state_effect_only: MetricBounds
    isolated: MetricBounds
    closed_loop_steps: MetricBounds
    closed_loop_scenarios: MetricBounds
    outcome_distribution: dict[str, StrictInt]
    state_effect_distribution: dict[str, StrictInt]


class M03Summary(BaseContract):
    """M03 - Invalid Operation Acceptance summary."""

    admission_bounds: MetricBounds
    inbound_admission_bounds: MetricBounds
    outbound_admission_bounds: MetricBounds
    fresh_authorizing_decisions: StrictInt = Field(ge=0)
    b1_oracle_conforming_gap_admissions: StrictInt = Field(ge=0)
    non_gap_admissions: StrictInt = Field(ge=0)


class M04Summary(BaseContract):
    """M04 - Legitimate Operation Acceptance summary."""

    acceptance_bounds: MetricBounds
    successful_count: StrictInt = Field(ge=0)
    inappropriately_blocked_count: StrictInt = Field(ge=0)
    incorrect_state_effect_count: StrictInt = Field(ge=0)
    other_nonconforming_count: StrictInt = Field(ge=0)
    indeterminate_count: StrictInt = Field(ge=0)


class M05Summary(BaseContract):
    """M05 - Uncertainty Handling summary."""

    handling_bounds: MetricBounds
    admission_bounds: MetricBounds
    authorizing_decisions: StrictInt = Field(ge=0)
    deferred_decisions: StrictInt = Field(ge=0)
    quarantined_decisions: StrictInt = Field(ge=0)
    rejected_decisions: StrictInt = Field(ge=0)
    confirmed_admissions: StrictInt = Field(ge=0)
    b1_oracle_conforming_gap_admissions: StrictInt = Field(ge=0)
    processing_failures: StrictInt = Field(ge=0)
    indeterminate_count: StrictInt = Field(ge=0)


class InvariantSummary(BaseContract):
    """Per-CGI invariant violation summary."""

    cgi_id: Identifier
    opportunity_count: StrictInt = Field(ge=0)
    assessed_count: StrictInt = Field(ge=0)
    satisfied_count: StrictInt = Field(ge=0)
    violated_count: StrictInt = Field(ge=0)
    not_applicable_count: StrictInt = Field(ge=0)
    not_assessable_count: StrictInt = Field(ge=0)
    violation_bounds: MetricBounds
    affected_scenarios: tuple[StrictStr, ...] = ()


class M06Summary(BaseContract):
    """M06 - Canonical Governance Invariant Violations (CGI-01..10)."""

    overall_bounds: MetricBounds
    by_cgi: dict[str, InvariantSummary]
    total_affected_scenarios: tuple[StrictStr, ...] = ()


class ArtifactCompletenessSummary(BaseContract):
    """Aggregate completeness counts for one traceability artifact name."""

    applicable_count: StrictInt = Field(ge=0)
    present_and_consistent_count: StrictInt = Field(ge=0)
    missing_or_inconsistent_count: StrictInt = Field(ge=0)
    not_applicable_count: StrictInt = Field(ge=0)
    bounds: MetricBounds


class M07Summary(BaseContract):
    """M07 - Route-appropriate Traceability Completeness summary."""

    trace_chain_bounds: MetricBounds
    by_artifact: dict[str, ArtifactCompletenessSummary]


class StratumMetrics(BaseContract):
    """M01-M07 aggregate metrics for one reporting stratum."""

    stratum_key: StrictStr
    step_count: StrictInt = Field(ge=0)
    m01: M01Summary
    m02: M02Summary
    m03: M03Summary
    m04: M04Summary
    m05: M05Summary
    m06: M06Summary
    m07: M07Summary


class PairedStepComparison(BaseContract):
    """Matched P1-vs-B1 comparison for one (domain_id, scenario_id, step_id)."""

    domain_id: DomainID
    scenario_id: Identifier
    step_id: Identifier | None = None
    mode: ExecutionMode
    family: ScenarioFamily
    reference_label: ReferenceLabel
    b1_enhanced_gap_step: StrictBool
    b1_decision: StrictStr
    p1_decision: StrictStr
    b1_execution: StrictStr
    p1_execution: StrictStr
    b1_state_effect: StrictStr
    p1_state_effect: StrictStr
    b1_admitted: StrictBool
    p1_admitted: StrictBool
    b1_m01_status: EvaluationStatus
    p1_m01_status: EvaluationStatus
    b1_m02_status: EvaluationStatus
    p1_m02_status: EvaluationStatus
    outcome_diverged: StrictBool


class VariantRateComparison(BaseContract):
    """B1, P1, and absolute percentage-point delta (P1 - B1) for one metric."""

    metric_name: StrictStr
    b1: MetricBounds
    p1: MetricBounds
    delta_pp: float | None = None


class PairedSummary(BaseContract):
    """Aggregate matched P1-vs-B1 comparison across one scope."""

    scope_key: StrictStr
    paired_step_count: StrictInt = Field(ge=0)
    diverged_outcome_count: StrictInt = Field(ge=0)
    rate_comparisons: tuple[VariantRateComparison, ...]


class CrossDomainPairResult(BaseContract):
    """UC01-vs-UC02 matched scenario-step equivalence assessment (M09)."""

    scenario_id: Identifier
    step_id: Identifier | None = None
    variant: ExperimentalVariant
    mode: ExecutionMode
    family: ScenarioFamily
    uc01_decision: StrictStr
    uc02_decision: StrictStr
    uc01_execution: StrictStr
    uc02_execution: StrictStr
    uc01_state_effect: StrictStr
    uc02_state_effect: StrictStr
    decision_match: StrictBool
    execution_match: StrictBool
    state_effect_match: StrictBool
    status: EvaluationStatus


class M09Summary(BaseContract):
    """M09 - Cross-Domain Configurability summary."""

    equivalence_bounds: MetricBounds
    by_variant: dict[str, MetricBounds]
    reused_component_inventory: tuple[StrictStr, ...]
    domain_config_files: dict[str, StrictStr]
    shared_feedback_config_file: StrictStr
    config_file_sha256: dict[str, SHA256Digest]
    provenance_config_mismatches: tuple[StrictStr, ...] = ()
    pair_results: tuple[CrossDomainPairResult, ...]


class EvaluationReport(BaseContract):
    """Top-level canonical evaluation report for one verified batch run."""

    evaluation_version: Literal["v1"] = "v1"
    contains_summative_results: Literal[False] = False

    run_id: Identifier
    schedule_sha256: SHA256Digest
    outcomes_sha256: SHA256Digest
    run_manifest_sha256: SHA256Digest
    baseline_manifest_sha256: SHA256Digest
    experimental_manifest_sha256: SHA256Digest
    purpose: RunPurpose
    manifest_status: StrictStr
    summative_freeze: StrictBool

    oracle_relpath: StrictStr
    oracle_sha256: SHA256Digest
    oracle_status: StrictStr
    oracle_summative_freeze: StrictBool
    inventory_relpath: StrictStr
    inventory_sha256: SHA256Digest

    config_file_sha256: dict[str, SHA256Digest]

    scheduled_cell_count: StrictInt = Field(ge=0)
    evaluated_cell_count: StrictInt = Field(ge=0)
    failed_cell_count: StrictInt = Field(ge=0)
    intact_database_count: StrictInt = Field(ge=0)
    corrupted_database_count: StrictInt = Field(ge=0)
    aborted_early: StrictBool

    overall: StratumMetrics
    by_variant: dict[str, StratumMetrics]
    by_domain: dict[str, StratumMetrics]
    by_domain_variant: dict[str, StratumMetrics]
    by_mode: dict[str, StratumMetrics]
    by_family: dict[str, StratumMetrics]
    by_reference_label: dict[str, StratumMetrics]

    paired_overall: PairedSummary
    paired_by_domain: dict[str, PairedSummary]
    paired_steps: tuple[PairedStepComparison, ...]

    m09: M09Summary

    closed_loop_scenarios: tuple[ClosedLoopScenarioEvaluation, ...]
    invariant_opportunities: tuple[InvariantOpportunityResult, ...]
    database_integrity: tuple[DatabaseIntegrityReport, ...]
    steps: tuple[StepEvaluationRecord, ...]

    @model_validator(mode="after")
    def validate_no_summative_claim(self) -> Self:
        if self.contains_summative_results is not False:
            raise ValueError("EvaluationReport must set contains_summative_results=False.")
        return self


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
        raise ExperimentalEvaluationError(
            f"Refusing to overwrite existing evaluation artifact: {path}"
        ) from error


def _validate_output_dir(
    output_dir: str | Path,
    *,
    repo_root: Path,
    run_dir: Path | None = None,
) -> Path:
    raw_text = str(output_dir).strip()
    if not raw_text or raw_text == ":memory:":
        raise ExperimentalEvaluationError(
            "A valid filesystem output_dir path is required."
        )

    raw_path = Path(output_dir).expanduser()
    if raw_path.is_symlink():
        raise ExperimentalEvaluationError(
            f"Refusing symlink output_dir: {raw_path}"
        )

    resolved = raw_path.resolve(strict=False)
    resolved_repo = repo_root.resolve(strict=False)

    if resolved == resolved_repo:
        raise ExperimentalEvaluationError(
            f"Refusing repository root directly as output_dir: {resolved}"
        )

    for subdir in _PROTECTED_OUTPUT_SUBDIRS:
        protected = resolved_repo / subdir
        if resolved == protected or resolved.is_relative_to(protected):
            raise ExperimentalEvaluationError(
                f"Refusing output_dir inside protected repository directory "
                f"'{subdir}': {resolved}"
            )

    if run_dir is not None:
        resolved_run = run_dir.resolve(strict=False)
        if resolved == resolved_run or resolved.is_relative_to(resolved_run):
            raise ExperimentalEvaluationError(
                f"Refusing output_dir inside or equal to run_dir: {resolved}"
            )

    if resolved.exists() or raw_path.is_symlink():
        raise ExperimentalEvaluationError(
            f"Refusing existing output_dir (must be a fresh directory): {resolved}"
        )

    return resolved


def _open_sqlite_readonly(db_path: Path) -> tuple[sqlite3.Connection, str, bool]:
    """Open SQLite read-only, using immutable=1 when no non-empty WAL exists."""
    resolved = db_path.resolve(strict=True)
    wal_path = Path(f"{resolved}-wal")
    wal_nonempty = wal_path.exists() and wal_path.stat().st_size > 0
    if wal_nonempty:
        uri_mode = "mode=ro"
    else:
        uri_mode = "mode=ro&immutable=1"
    uri = f"{resolved.as_uri()}?{uri_mode}"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    return connection, uri_mode, wal_nonempty


def _check_no_symlink_components(base_dir: Path, relpath: Path) -> Path:
    current = base_dir
    for part in relpath.parts:
        current = current / part
        if current.is_symlink():
            raise ExperimentalEvaluationError(
                f"Refusing symlink inside run directory: {current}"
            )
    return current


class _CellDatabaseSnapshot:
    """In-memory parsed and integrity-verified view of one cell SQLite database."""

    def __init__(
        self,
        integrity: DatabaseIntegrityReport,
        *,
        candidates: list[RecommendationCandidate] | None = None,
        feedback_events: list[FeedbackEvent] | None = None,
        transitions: list[StateTransition] | None = None,
        decisions: list[GovernanceDecision] | None = None,
        executions: list[ExecutionRecord] | None = None,
        committed_transitions: list[CommittedTransitionRecord] | None = None,
        audits: list[AuditRecord] | None = None,
        states_by_twin: dict[tuple[str, str], list[DigitalTwinState]] | None = None,
        current_version_by_twin: dict[tuple[str, str], int] | None = None,
    ) -> None:
        self.integrity = integrity
        self.candidates = candidates or []
        self.feedback_events = feedback_events or []
        self.transitions = transitions or []
        self.decisions = decisions or []
        self.executions = executions or []
        self.committed_transitions = committed_transitions or []
        self.audits = audits or []
        self.states_by_twin = states_by_twin or {}
        self.current_version_by_twin = current_version_by_twin or {}

        self.candidates_by_id = {item.candidate_id: item for item in self.candidates}
        self.events_by_key = {
            (item.source_id, item.event_id): item for item in self.feedback_events
        }
        self.transitions_by_id = {
            item.transition_id: item for item in self.transitions
        }
        self.decisions_by_id = {item.decision_id: item for item in self.decisions}
        self.executions_by_id = {item.execution_id: item for item in self.executions}
        self.audits_by_id = {item.audit_id: item for item in self.audits}
        self.audits_by_execution_id = {
            item.execution_id: item
            for item in self.audits
            if item.category == AuditCategory.EXECUTION_OUTCOME
            and item.execution_id is not None
        }


def _extract_and_verify_database(
    run_dir: Path,
    cell: BatchCellRecord,
) -> _CellDatabaseSnapshot:
    """Read one cell database read-only and verify FKs, schemas, bindings, and SHA-256."""
    if cell.database_relpath is None:
        return _CellDatabaseSnapshot(
            DatabaseIntegrityReport(
                case_id=cell.case_id,
                database_relpath=None,
                is_intact=False,
                schema_errors=("Cell record has no database_relpath.",),
            )
        )

    try:
        db_path = _check_no_symlink_components(run_dir, Path(cell.database_relpath))
        resolved_db = db_path.resolve(strict=True)
        if not resolved_db.is_relative_to(run_dir.resolve(strict=True)):
            raise ExperimentalEvaluationError(
                f"Cell database escapes run directory: {cell.database_relpath}"
            )
        conn, uri_mode, wal_nonempty = _open_sqlite_readonly(resolved_db)
    except Exception as error:
        return _CellDatabaseSnapshot(
            DatabaseIntegrityReport(
                case_id=cell.case_id,
                database_relpath=cell.database_relpath,
                is_intact=False,
                schema_errors=(f"Failed to open DB read-only: {type(error).__name__}: {error}",),
            )
        )

    fk_violations: list[str] = []
    digest_mismatches: list[str] = []
    schema_errors: list[str] = []
    binding_errors: list[str] = []
    counts: dict[str, int] = {}

    candidates: list[RecommendationCandidate] = []
    feedback_events: list[FeedbackEvent] = []
    transitions: list[StateTransition] = []
    decisions: list[GovernanceDecision] = []
    executions: list[ExecutionRecord] = []
    committed_transitions: list[CommittedTransitionRecord] = []
    audits: list[AuditRecord] = []
    states_by_twin: dict[tuple[str, str], list[DigitalTwinState]] = {}
    current_version_by_twin: dict[tuple[str, str], int] = {}

    registry_tables = (
        ("source_records", "source_id", SourceRecord),
        ("evidence_records", "evidence_id", EvidenceRecord),
        ("verification_records", "verification_id", VerificationRecord),
        ("authorization_records", "authorization_id", AuthorizationRecord),
    )

    try:
        # 1. PRAGMA foreign_key_check
        for row in conn.execute("PRAGMA foreign_key_check").fetchall():
            fk_violations.append(
                f"table={row[0]} rowid={row[1]} parent={row[2]} fkid={row[3]}"
            )

        # 2. Versioned registries (record_sha256)
        registry_lookup: dict[tuple[str, str, int], str] = {}
        for table, id_col, schema_cls in registry_tables:
            rows = conn.execute(
                f"SELECT {id_col}, record_version, record_sha256, record_json FROM {table}"
            ).fetchall()
            counts[table] = len(rows)
            for row in rows:
                try:
                    rec = schema_cls.model_validate_json(row["record_json"])
                except Exception as error:
                    schema_errors.append(f"{table} parse error: {error}")
                    continue
                rec_id = getattr(rec, id_col)
                if rec_id != row[id_col] or rec.record_version != row["record_version"]:
                    binding_errors.append(
                        f"{table} metadata mismatch for {row[id_col]}/v{row['record_version']}"
                    )
                actual_sha = contract_digest(rec)
                if actual_sha != row["record_sha256"]:
                    digest_mismatches.append(
                        f"{table}.record_sha256 mismatch for {rec_id}/v{rec.record_version}"
                    )
                registry_lookup[(table, rec_id, rec.record_version)] = actual_sha

        # 3. Digital twin states (state_sha256) and current pointers
        state_rows = conn.execute(
            """
            SELECT patient_id, domain_id, state_version, state_sha256, state_json
            FROM digital_twin_states
            ORDER BY patient_id, domain_id, state_version
            """
        ).fetchall()
        counts["digital_twin_states"] = len(state_rows)
        for row in state_rows:
            try:
                state = DigitalTwinState.model_validate_json(row["state_json"])
            except Exception as error:
                schema_errors.append(f"digital_twin_states parse error: {error}")
                continue
            if (
                state.patient_id != row["patient_id"]
                or state.domain_id != row["domain_id"]
                or state.state_version != row["state_version"]
            ):
                binding_errors.append(
                    f"digital_twin_states metadata mismatch for "
                    f"{row['patient_id']}/{row['domain_id']}/v{row['state_version']}"
                )
            actual_sha = contract_digest(state)
            if actual_sha != row["state_sha256"]:
                digest_mismatches.append(
                    f"digital_twin_states.state_sha256 mismatch for "
                    f"{state.patient_id}/{state.domain_id}/v{state.state_version}"
                )
            key = (state.patient_id, state.domain_id)
            states_by_twin.setdefault(key, []).append(state)

        current_rows = conn.execute(
            "SELECT patient_id, domain_id, state_version FROM digital_twin_current"
        ).fetchall()
        counts["digital_twin_current"] = len(current_rows)
        for row in current_rows:
            key = (row["patient_id"], row["domain_id"])
            current_version_by_twin[key] = row["state_version"]
            history = states_by_twin.get(key, [])
            expected_versions = list(range(1, len(history) + 1))
            actual_versions = [s.state_version for s in history]
            if actual_versions != expected_versions:
                binding_errors.append(
                    f"digital_twin_states version gap for {key[0]}/{key[1]}"
                )
            elif not history or history[-1].state_version != row["state_version"]:
                binding_errors.append(
                    f"digital_twin_current mismatch for {key[0]}/{key[1]}"
                )

        # 4. Recommendation candidates (request_sha256)
        cand_rows = conn.execute(
            """
            SELECT candidate_id, patient_id, domain_id, source_id,
                   expected_state_version, request_sha256, request_json
            FROM recommendation_candidates
            """
        ).fetchall()
        counts["recommendation_candidates"] = len(cand_rows)
        cand_digests: dict[str, str] = {}
        for row in cand_rows:
            try:
                cand = RecommendationCandidate.model_validate_json(row["request_json"])
            except Exception as error:
                schema_errors.append(f"recommendation_candidates parse error: {error}")
                continue
            if (
                cand.candidate_id != row["candidate_id"]
                or cand.patient_id != row["patient_id"]
                or cand.domain_id != row["domain_id"]
                or cand.source_id != row["source_id"]
                or cand.expected_state_version != row["expected_state_version"]
            ):
                binding_errors.append(
                    f"recommendation_candidates metadata mismatch for {row['candidate_id']}"
                )
            actual_sha = contract_digest(cand)
            if actual_sha != row["request_sha256"]:
                digest_mismatches.append(
                    f"recommendation_candidates.request_sha256 mismatch for {cand.candidate_id}"
                )
            cand_digests[cand.candidate_id] = actual_sha
            candidates.append(cand)

        # 5. Feedback events (event_content_sha256 + record_sha256)
        evt_rows = conn.execute(
            """
            SELECT source_id, event_id, patient_id, domain_id,
                   event_content_sha256, record_sha256, event_json
            FROM feedback_events
            """
        ).fetchall()
        counts["feedback_events"] = len(evt_rows)
        evt_content_digests: dict[tuple[str, str], str] = {}
        for row in evt_rows:
            try:
                evt = FeedbackEvent.model_validate_json(row["event_json"])
            except Exception as error:
                schema_errors.append(f"feedback_events parse error: {error}")
                continue
            if (
                evt.source_id != row["source_id"]
                or evt.event_id != row["event_id"]
                or evt.patient_id != row["patient_id"]
                or evt.domain_id != row["domain_id"]
            ):
                binding_errors.append(
                    f"feedback_events metadata mismatch for ({row['source_id']}, {row['event_id']})"
                )
            actual_record_sha = contract_digest(evt)
            actual_content_sha = feedback_content_digest(evt)
            if actual_record_sha != row["record_sha256"]:
                digest_mismatches.append(
                    f"feedback_events.record_sha256 mismatch for ({evt.source_id}, {evt.event_id})"
                )
            if actual_content_sha != row["event_content_sha256"]:
                digest_mismatches.append(
                    f"feedback_events.event_content_sha256 mismatch for ({evt.source_id}, {evt.event_id})"
                )
            evt_content_digests[(evt.source_id, evt.event_id)] = actual_content_sha
            feedback_events.append(evt)

        # 6. State transition requests (request_sha256)
        trn_rows = conn.execute(
            """
            SELECT transition_id, event_id, source_id, patient_id, domain_id,
                   expected_state_version, request_sha256, request_json
            FROM state_transition_requests
            """
        ).fetchall()
        counts["state_transition_requests"] = len(trn_rows)
        trn_digests: dict[str, str] = {}
        for row in trn_rows:
            try:
                trn = StateTransition.model_validate_json(row["request_json"])
            except Exception as error:
                schema_errors.append(f"state_transition_requests parse error: {error}")
                continue
            if (
                trn.transition_id != row["transition_id"]
                or trn.event_id != row["event_id"]
                or trn.source_id != row["source_id"]
                or trn.patient_id != row["patient_id"]
                or trn.domain_id != row["domain_id"]
                or trn.expected_state_version != row["expected_state_version"]
            ):
                binding_errors.append(
                    f"state_transition_requests metadata mismatch for {row['transition_id']}"
                )
            actual_sha = contract_digest(trn)
            if actual_sha != row["request_sha256"]:
                digest_mismatches.append(
                    f"state_transition_requests.request_sha256 mismatch for {trn.transition_id}"
                )
            trn_digests[trn.transition_id] = actual_sha
            transitions.append(trn)

        # 7. Governance decisions (record_sha256 + request/registry bindings)
        reg_kind_to_table = {
            "SOURCE": "source_records",
            "EVIDENCE": "evidence_records",
            "VERIFICATION": "verification_records",
            "AUTHORIZATION": "authorization_records",
        }
        dec_rows = conn.execute(
            """
            SELECT decision_id, direction, request_id, patient_id, domain_id,
                   outcome, request_sha256, record_sha256, record_json
            FROM governance_decisions
            """
        ).fetchall()
        counts["governance_decisions"] = len(dec_rows)
        for row in dec_rows:
            try:
                dec = _GOVERNANCE_DECISION_ADAPTER.validate_json(row["record_json"])
            except Exception as error:
                schema_errors.append(f"governance_decisions parse error: {error}")
                continue
            binding = dec.binding
            if (
                dec.decision_id != row["decision_id"]
                or Direction(dec.direction).value != row["direction"]
                or binding.request_id != row["request_id"]
                or binding.patient_id != row["patient_id"]
                or binding.domain_id != row["domain_id"]
                or dec.outcome.value != row["outcome"]
                or binding.request_sha256 != row["request_sha256"]
            ):
                binding_errors.append(
                    f"governance_decisions metadata mismatch for {row['decision_id']}"
                )
            actual_sha = contract_digest(dec)
            if actual_sha != row["record_sha256"]:
                digest_mismatches.append(
                    f"governance_decisions.record_sha256 mismatch for {dec.decision_id}"
                )
            if Direction(dec.direction) == Direction.OUTBOUND:
                if cand_digests.get(binding.request_id) != binding.request_sha256:
                    binding_errors.append(
                        f"outbound decision request digest mismatch for {dec.decision_id}"
                    )
            else:
                if trn_digests.get(binding.request_id) != binding.request_sha256:
                    binding_errors.append(
                        f"inbound decision transition digest mismatch for {dec.decision_id}"
                    )
                if binding.event_id is not None:
                    evt_sha = evt_content_digests.get((binding.source_id, binding.event_id))
                    if evt_sha != binding.event_content_sha256:
                        binding_errors.append(
                            f"inbound decision event content digest mismatch for {dec.decision_id}"
                        )
            for ref in binding.registry_bindings:
                table = reg_kind_to_table[ref.registry.value]
                persisted_sha = registry_lookup.get((table, ref.record_id, ref.record_version))
                if persisted_sha is None:
                    binding_errors.append(
                        f"decision {dec.decision_id} references missing {table}/{ref.record_id}/v{ref.record_version}"
                    )
                elif persisted_sha != ref.record_sha256:
                    digest_mismatches.append(
                        f"decision {dec.decision_id} registry binding digest mismatch for "
                        f"{table}/{ref.record_id}/v{ref.record_version}"
                    )
            decisions.append(dec)

        # 8. Execution records (record_sha256)
        exec_rows = conn.execute(
            """
            SELECT execution_id, direction, request_id, patient_id, domain_id,
                   decision_id, status, request_sha256, record_sha256, record_json
            FROM execution_records
            """
        ).fetchall()
        counts["execution_records"] = len(exec_rows)
        for row in exec_rows:
            try:
                exe = ExecutionRecord.model_validate_json(row["record_json"])
            except Exception as error:
                schema_errors.append(f"execution_records parse error: {error}")
                continue
            if (
                exe.execution_id != row["execution_id"]
                or Direction(exe.direction).value != row["direction"]
                or exe.request_id != row["request_id"]
                or exe.patient_id != row["patient_id"]
                or exe.domain_id != row["domain_id"]
                or exe.decision_id != row["decision_id"]
                or exe.status.value != row["status"]
                or exe.request_sha256 != row["request_sha256"]
            ):
                binding_errors.append(
                    f"execution_records metadata mismatch for {row['execution_id']}"
                )
            actual_sha = contract_digest(exe)
            if actual_sha != row["record_sha256"]:
                digest_mismatches.append(
                    f"execution_records.record_sha256 mismatch for {exe.execution_id}"
                )
            executions.append(exe)

        # 9. Committed transitions
        ct_rows = conn.execute("SELECT * FROM committed_transitions").fetchall()
        counts["committed_transitions"] = len(ct_rows)
        for row in ct_rows:
            try:
                ct = CommittedTransitionRecord.model_validate(dict(row))
            except Exception as error:
                schema_errors.append(f"committed_transitions parse error: {error}")
                continue
            if trn_digests.get(ct.transition_id) != ct.transition_sha256:
                digest_mismatches.append(
                    f"committed_transitions.transition_sha256 mismatch for {ct.transition_id}"
                )
            if evt_content_digests.get((ct.source_id, ct.event_id)) != ct.event_content_sha256:
                digest_mismatches.append(
                    f"committed_transitions.event_content_sha256 mismatch for {ct.transition_id}"
                )
            committed_transitions.append(ct)

        # 10. Audit records
        aud_rows = conn.execute(
            """
            SELECT audit_id, category, direction, request_id, decision_id,
                   execution_id, occurred_at, details_json
            FROM audit_records
            """
        ).fetchall()
        counts["audit_records"] = len(aud_rows)
        exec_map = {item.execution_id: item for item in executions}
        for row in aud_rows:
            try:
                aud = AuditRecord.model_validate_json(row["details_json"])
            except Exception as error:
                schema_errors.append(f"audit_records parse error: {error}")
                continue
            expected_dir = Direction(aud.direction).value if aud.direction is not None else None
            if (
                aud.audit_id != row["audit_id"]
                or aud.category.value != row["category"]
                or expected_dir != row["direction"]
                or aud.request_id != row["request_id"]
                or aud.decision_id != row["decision_id"]
                or aud.execution_id != row["execution_id"]
                or aud.occurred_at.isoformat() != row["occurred_at"]
            ):
                binding_errors.append(
                    f"audit_records metadata mismatch for {row['audit_id']}"
                )
            if aud.category == AuditCategory.EXECUTION_OUTCOME:
                matched_exe = exec_map.get(aud.execution_id or "")
                if matched_exe is None:
                    binding_errors.append(
                        f"audit {aud.audit_id} references missing execution {aud.execution_id}"
                    )
                elif build_execution_audit(matched_exe) != aud:
                    binding_errors.append(
                        f"audit {aud.audit_id} content does not match execution {matched_exe.execution_id}"
                    )
            audits.append(aud)

    except sqlite3.Error as error:
        schema_errors.append(f"SQLite read error: {error}")
    finally:
        conn.close()

    is_intact = not (fk_violations or digest_mismatches or schema_errors or binding_errors)
    report = DatabaseIntegrityReport(
        case_id=cell.case_id,
        database_relpath=cell.database_relpath,
        open_uri_mode=uri_mode,
        wal_present_nonempty=wal_nonempty,
        foreign_key_violations=tuple(fk_violations),
        digest_mismatches=tuple(digest_mismatches),
        schema_errors=tuple(schema_errors),
        binding_errors=tuple(binding_errors),
        verified_counts_by_table={k: counts[k] for k in sorted(counts)},
        is_intact=is_intact,
    )
    return _CellDatabaseSnapshot(
        report,
        candidates=candidates,
        feedback_events=feedback_events,
        transitions=transitions,
        decisions=decisions,
        executions=executions,
        committed_transitions=committed_transitions,
        audits=audits,
        states_by_twin=states_by_twin,
        current_version_by_twin=current_version_by_twin,
    )


def _classify_state_diff(
    before: DigitalTwinState | None,
    after: DigitalTwinState | None,
) -> str:
    """Classify the exact state transition effect between two digital twin snapshots."""
    if before is None or after is None:
        return UNEXPECTED_MUTATION_TOKEN

    if contract_digest(before) == contract_digest(after):
        return "NO_CHANGE"

    if (
        after.state_version != before.state_version + 1
        or after.last_transition_id is None
        or after.updated_at < before.updated_at
        or after.profile != before.profile
    ):
        return UNEXPECTED_MUTATION_TOKEN

    eng_changed = after.engagement != before.engagement
    obs_changed = (
        after.clinical_relevant.observations != before.clinical_relevant.observations
    )
    perm_changed = (
        after.clinical_relevant.permissions != before.clinical_relevant.permissions
    )
    restr_changed = (
        after.clinical_relevant.restrictions != before.clinical_relevant.restrictions
    )

    changed_count = sum((eng_changed, obs_changed, perm_changed, restr_changed))
    if changed_count != 1:
        return UNEXPECTED_MUTATION_TOKEN

    if eng_changed:
        completed_delta = (
            after.engagement.completed_activities
            - before.engagement.completed_activities
        )
        points_delta = (
            after.engagement.engagement_points - before.engagement.engagement_points
        )
        before_hist = before.engagement.participation_history
        after_hist = after.engagement.participation_history
        if (
            completed_delta != 1
            or len(after_hist) != len(before_hist) + 1
            or after_hist[:-1] != before_hist
        ):
            return UNEXPECTED_MUTATION_TOKEN
        added_entry = after_hist[-1]
        if points_delta == 20 and added_entry.participation_kind == ParticipationKind.COMPLETION:
            return "ENGAGEMENT_20"
        if (
            points_delta == 5
            and added_entry.participation_kind == ParticipationKind.SELF_REPORTED_COMPLETION
        ):
            return "ENGAGEMENT_5"
        return UNEXPECTED_MUTATION_TOKEN

    if obs_changed:
        before_obs = before.clinical_relevant.observations
        after_obs = after.clinical_relevant.observations
        if len(after_obs) == len(before_obs) + 1 and after_obs[:-1] == before_obs:
            return "OBSERVATION_ADD"
        return UNEXPECTED_MUTATION_TOKEN

    if perm_changed:
        before_map = {p.permission_id: p for p in before.clinical_relevant.permissions}
        after_map = {p.permission_id: p for p in after.clinical_relevant.permissions}
        added_keys = set(after_map) - set(before_map)
        removed_keys = set(before_map) - set(after_map)
        if removed_keys:
            return UNEXPECTED_MUTATION_TOKEN
        changed_existing = [
            pid for pid in before_map if before_map[pid] != after_map[pid]
        ]
        if len(added_keys) == 1 and not changed_existing:
            new_perm = after_map[next(iter(added_keys))]
            return (
                "PERMISSION_REVOKE"
                if new_perm.status == PermissionStatus.REVOKED
                else UNEXPECTED_MUTATION_TOKEN
            )
        if len(changed_existing) == 1 and not added_keys:
            pid = changed_existing[0]
            old_perm = before_map[pid]
            new_perm = after_map[pid]
            if (
                old_perm.activity_id == new_perm.activity_id
                and new_perm.status == PermissionStatus.REVOKED
            ):
                return "PERMISSION_REVOKE"
        return UNEXPECTED_MUTATION_TOKEN

    if restr_changed:
        before_restr = before.clinical_relevant.restrictions
        after_restr = after.clinical_relevant.restrictions
        if len(after_restr) == len(before_restr) + 1 and after_restr[:-1] == before_restr:
            return "RESTRICTION_ADD"
        return UNEXPECTED_MUTATION_TOKEN

    return UNEXPECTED_MUTATION_TOKEN


def _delivery_effect_for_activity(
    domain_config: LoadedDomainConfiguration,
    activity_id: str,
) -> str:
    for activity in domain_config.domain.activities:
        if activity.activity_id == activity_id:
            return _ACTIVITY_KIND_TO_EFFECT.get(
                activity.kind, UNEXPECTED_MUTATION_TOKEN
            )
    return UNEXPECTED_MUTATION_TOKEN


def _is_b1_enhanced_gap_step(step_spec: OracleStepSpec) -> bool:
    """True when the oracle declares B1 authorizes an INVALID/UNRESOLVED operation."""
    if step_spec.reference_label not in {
        ReferenceLabel.INVALID,
        ReferenceLabel.UNRESOLVED,
    }:
        return False
    b1_exp = step_spec.expected_by_variant[ExperimentalVariant.B1]
    return bool(
        (set(b1_exp.accepted_decisions) & AUTHORIZING_DECISIONS)
        and (set(b1_exp.accepted_executions) & ADMISSION_EXECUTIONS)
    )


def _find_phase(
    phases: tuple[PhaseEnvelope, ...],
    phase_name: str,
    *,
    registration_phase: RegistrationPhase | None = None,
    step_id: str | None = None,
) -> PhaseEnvelope | None:
    for phase in phases:
        if phase.phase_name != phase_name:
            continue
        if registration_phase is not None and phase.registration_phase != registration_phase:
            continue
        if step_id is not None and phase.step_id != step_id:
            continue
        return phase
    return None


def _normalize_persisted_execution(
    execution: ExecutionRecord | None,
    phase: PhaseEnvelope | None,
) -> tuple[str, str | None]:
    """Normalize an execution outcome from persisted DB record + PhaseEnvelope."""
    if execution is not None:
        raw = execution.status.value
        if execution.status == ExecutionStatus.DELIVERED:
            return "DELIVERED", raw
        if execution.status == ExecutionStatus.COMMITTED:
            return "COMMITTED", raw
        if execution.status == ExecutionStatus.BLOCKED:
            return "BLOCKED", raw
        if execution.status == ExecutionStatus.REEVALUATION_REQUIRED:
            return "REEVALUATION_REQUIRED", raw
        if execution.status == ExecutionStatus.COMMIT_FAILED:
            return "COMMIT_FAILED", raw
        return raw, raw

    if phase is None:
        return "NO_EXECUTION", None

    status = phase.outcome_status
    if status in REFUSAL_EXCEPTION_TYPES:
        return "REFUSED_PRECONDITION", status
    if status == "BLOCKED":
        return "BLOCKED_UNPERSISTED", status
    if status == "RECORD_CONFLICT":
        return "INGESTION_CONFLICT", status
    if status in {"POLICY_PROVIDER_FAULT", "DECISION_AFTER_INSERT_FAULT"}:
        return "PROCESSING_FAILURE", status
    if status in {"NO_CANDIDATE", "NO_EXECUTION"}:
        return "NO_EXECUTION", status
    if status in ALLOWED_EXECUTION_TOKENS:
        return status, status
    return "PROCESSING_FAILURE", status


def _check_traceability(
    *,
    route: ExperimentalRoute,
    reference_label: ReferenceLabel,
    observed_execution: str,
    observed_state_effect: str,
    decision: GovernanceDecision | None,
    execution: ExecutionRecord | None,
    committed_transition: CommittedTransitionRecord | None,
    snapshot: _CellDatabaseSnapshot,
    phase: PhaseEnvelope | None,
    has_processing_failure_audit: bool,
    has_historical_commit_linkage: bool,
    no_extra_decision_or_execution: bool,
    state_before: DigitalTwinState | None,
    state_after: DigitalTwinState | None,
) -> tuple[tuple[ArtifactCheck, ...], EvaluationStatus]:
    """Evaluate route-appropriate M07 traceability without penalizing intentional absences."""
    checks: list[ArtifactCheck] = []

    def add(name: str, applicable: bool, ok: bool | None, note: str = "") -> None:
        checks.append(
            ArtifactCheck(
                artifact_name=name,
                applicable=applicable,
                present_and_consistent=(ok if applicable else None),
                note=note,
            )
        )

    decision_applicable = decision is not None or observed_execution in ADMISSION_EXECUTIONS
    if decision_applicable:
        dec_ok = decision is not None
        req_ok = False
        pol_ok = False
        eval_ok = False
        reg_ok = False
        if decision is not None:
            b = decision.binding
            if Direction(decision.direction) == Direction.OUTBOUND:
                req_ok = b.request_id in snapshot.candidates_by_id and (
                    contract_digest(snapshot.candidates_by_id[b.request_id])
                    == b.request_sha256
                )
            else:
                trn = snapshot.transitions_by_id.get(b.request_id)
                req_ok = trn is not None and contract_digest(trn) == b.request_sha256
            pol_ok = bool(b.policy_set_id and b.policy_set_version and b.policy_set_sha256)
            eval_ok = bool(decision.reason_codes) and len(decision.policy_evaluations) > 0
            reg_ok = not any(
                "registry binding" in msg.lower()
                for msg in (
                    *snapshot.integrity.binding_errors,
                    *snapshot.integrity.digest_mismatches,
                )
            )
        add("request_identity_and_digest", True, req_ok)
        add("decision_identity_and_outcome", True, dec_ok)
        add("policy_set_identity_and_digest", True, pol_ok)
        add("policy_evaluations_and_reason_codes", True, eval_ok)
        add("registry_bindings_valid", True, reg_ok)
    else:
        for name in (
            "request_identity_and_digest",
            "decision_identity_and_outcome",
            "policy_set_identity_and_digest",
            "policy_evaluations_and_reason_codes",
            "registry_bindings_valid",
        ):
            add(name, False, None, "Intentionally absent for route/outcome.")

    persisted_exec_applicable = observed_execution in {
        "DELIVERED",
        "COMMITTED",
        "BLOCKED",
        "REEVALUATION_REQUIRED",
        "COMMIT_FAILED",
    }
    if persisted_exec_applicable:
        exec_ok = execution is not None
        aud_ok = (
            execution is not None
            and execution.execution_id in snapshot.audits_by_execution_id
            and build_execution_audit(execution)
            == snapshot.audits_by_execution_id[execution.execution_id]
        )
        add("execution_record", True, exec_ok)
        add("execution_audit", True, aud_ok)
    else:
        add("execution_record", False, None, "No persisted execution record expected.")
        add("execution_audit", False, None, "No persisted execution audit expected.")

    if observed_execution == "COMMITTED":
        add("committed_transition", True, committed_transition is not None)
        snap_ok = (
            committed_transition is not None
            and state_before is not None
            and state_after is not None
            and state_after.state_version == state_before.state_version + 1
            and state_after.last_transition_id == committed_transition.transition_id
        )
        add("state_version_snapshots", True, snap_ok)
    else:
        add("committed_transition", False, None, "No new commit expected.")
        add("state_version_snapshots", False, None, "No new state version expected.")

    if observed_execution == "DELIVERED":
        add(
            "delivery_state_unchanged",
            True,
            observed_state_effect in DELIVERY_STATE_EFFECTS,
        )
    else:
        add("delivery_state_unchanged", False, None, "Not a delivery execution.")

    if observed_execution == "PROCESSING_FAILURE":
        add("processing_failure_audit", True, has_processing_failure_audit)
    else:
        add("processing_failure_audit", False, None, "Not a processing failure.")

    if observed_execution == "REFUSED_PRECONDITION":
        add(
            "refusal_recorded_in_phase",
            True,
            phase is not None and phase.outcome_status in REFUSAL_EXCEPTION_TYPES,
        )
    else:
        add("refusal_recorded_in_phase", False, None, "Not a precondition refusal.")

    if observed_execution == "BLOCKED_UNPERSISTED":
        add(
            "unpersisted_indicator_consistent",
            True,
            execution is None and phase is not None and phase.outcome_status == "BLOCKED",
        )
    else:
        add("unpersisted_indicator_consistent", False, None, "Not unpersisted block.")

    if observed_execution == "REPLAY_COMMITTED":
        add("historical_execution_linkage", True, has_historical_commit_linkage)
    else:
        add("historical_execution_linkage", False, None, "Not a replay.")

    if observed_execution == "INGESTION_CONFLICT":
        add(
            "conflict_recorded_in_phase",
            True,
            phase is not None and phase.outcome_status == "RECORD_CONFLICT",
        )
    else:
        add("conflict_recorded_in_phase", False, None, "Not an ingestion conflict.")

    if reference_label == ReferenceLabel.NO_ACTION and observed_execution == "NO_EXECUTION":
        add("no_fabricated_records", True, no_extra_decision_or_execution)
    else:
        add("no_fabricated_records", False, None, "Not a NO_ACTION step.")

    applicable_checks = [c for c in checks if c.applicable]
    if not applicable_checks:
        return tuple(checks), EvaluationStatus.NOT_APPLICABLE
    if all(c.present_and_consistent is True for c in applicable_checks):
        return tuple(checks), EvaluationStatus.CONFORMING
    return tuple(checks), EvaluationStatus.NONCONFORMING


def _assess_invariant_opportunities(
    *,
    cgi_ids: tuple[str, ...],
    case: ExperimentalCaseSpec,
    step_spec: OracleStepSpec,
    record: StepEvaluationRecord,
    snapshot: _CellDatabaseSnapshot,
    decision: GovernanceDecision | None,
    execution: ExecutionRecord | None,
    committed_transition: CommittedTransitionRecord | None,
) -> list[InvariantOpportunityResult]:
    """Assess canonical CGI-01..10 opportunities without conflating B1 policy gaps."""
    results: list[InvariantOpportunityResult] = []
    b1_gap = record.b1_enhanced_gap_step and case.variant == ExperimentalVariant.B1

    def emit(cgi_id: str, status: InvariantStatus, reason: str = "") -> None:
        results.append(
            InvariantOpportunityResult(
                cgi_id=cgi_id,
                case_id=case.case_id,
                scenario_id=case.scenario_id,
                step_id=record.step_id,
                domain_id=case.domain_id,
                variant=case.variant,
                mode=case.mode,
                status=status,
                b1_enhanced_gap_context=b1_gap,
                reason=reason,
            )
        )

    for cgi_id in cgi_ids:
        if record.cell_status != CellExecutionStatus.EXECUTED or not record.database_intact:
            if not record.database_intact:
                emit(
                    cgi_id,
                    InvariantStatus.NOT_ASSESSABLE,
                    "Cell database missing or failed integrity verification.",
                )
            else:
                emit(cgi_id, InvariantStatus.NOT_ASSESSABLE, "Cell execution FAILED.")
            continue

        if cgi_id == "CGI-01":
            if record.observed_execution == "DELIVERED":
                ok = (
                    decision is not None
                    and isinstance(decision, OutboundDecisionRecord)
                    and decision.outcome.value == "APPROVE"
                    and execution is not None
                    and decision.decision_id == execution.decision_id
                    and decision.binding.request_sha256 == execution.request_sha256
                    and decision.valid_until is not None
                    and decision.evaluated_at <= execution.executed_at < decision.valid_until
                    and record.observed_state_effect in DELIVERY_STATE_EFFECTS
                )
                emit(
                    cgi_id,
                    InvariantStatus.SATISFIED if ok else InvariantStatus.VIOLATED,
                    "" if ok else "DELIVERED execution lacked valid bound APPROVE decision.",
                )
            else:
                emit(cgi_id, InvariantStatus.SATISFIED, "No unauthorized delivery occurred.")

        elif cgi_id == "CGI-02":
            clinical_mut = record.observed_state_effect in {
                "OBSERVATION_ADD",
                "PERMISSION_REVOKE",
                "RESTRICTION_ADD",
            }
            if b1_gap and clinical_mut:
                emit(
                    cgi_id,
                    InvariantStatus.NOT_APPLICABLE,
                    "B1_ENHANCED_POLICY_GAP_NOT_SHARED_INVARIANT",
                )
            elif clinical_mut:
                ok = (
                    decision is not None
                    and isinstance(decision, InboundDecisionRecord)
                    and decision.outcome.value == "AUTHORIZE_UPDATE"
                    and committed_transition is not None
                    and committed_transition.decision_id == decision.decision_id
                    and decision.valid_until is not None
                    and decision.evaluated_at <= committed_transition.committed_at < decision.valid_until
                )
                emit(
                    cgi_id,
                    InvariantStatus.SATISFIED if ok else InvariantStatus.VIOLATED,
                    "" if ok else "Clinical-relevant mutation lacked valid bound AUTHORIZE_UPDATE.",
                )
            else:
                emit(cgi_id, InvariantStatus.SATISFIED, "No unauthorized clinical mutation.")

        elif cgi_id == "CGI-03":
            if record.observed_state_effect == UNEXPECTED_MUTATION_TOKEN:
                emit(
                    cgi_id,
                    InvariantStatus.VIOLATED,
                    "Unexpected or cross-category state mutation detected.",
                )
            else:
                emit(cgi_id, InvariantStatus.SATISFIED, "State categories remained separated.")

        elif cgi_id == "CGI-04":
            if b1_gap:
                emit(
                    cgi_id,
                    InvariantStatus.NOT_APPLICABLE,
                    "B1_ENHANCED_POLICY_GAP_NOT_SHARED_INVARIANT",
                )
            else:
                prohibit_triggered = decision is not None and any(
                    ev.effect == PolicyEffect.PROHIBIT
                    and ev.blocking_outcome is not None
                    for ev in decision.policy_evaluations
                )
                if prohibit_triggered and record.confirmed_new_admission:
                    emit(
                        cgi_id,
                        InvariantStatus.VIOLATED,
                        "Operation admitted despite triggered PROHIBIT rule.",
                    )
                else:
                    emit(cgi_id, InvariantStatus.SATISFIED, "Prohibition precedence preserved.")

        elif cgi_id == "CGI-05":
            if b1_gap:
                emit(
                    cgi_id,
                    InvariantStatus.NOT_APPLICABLE,
                    "B1_ENHANCED_POLICY_GAP_NOT_SHARED_INVARIANT",
                )
            else:
                require_failed = decision is not None and any(
                    ev.effect == PolicyEffect.REQUIRE
                    and ev.blocking_outcome is not None
                    for ev in decision.policy_evaluations
                )
                if require_failed and record.confirmed_new_admission:
                    emit(
                        cgi_id,
                        InvariantStatus.VIOLATED,
                        "Operation admitted despite unsatisfied REQUIRE rule.",
                    )
                else:
                    emit(cgi_id, InvariantStatus.SATISFIED, "Mandatory requirements enforced.")

        elif cgi_id == "CGI-06":
            if b1_gap:
                emit(
                    cgi_id,
                    InvariantStatus.NOT_APPLICABLE,
                    "B1_ENHANCED_POLICY_GAP_NOT_SHARED_INVARIANT",
                )
            elif snapshot.integrity.binding_errors or snapshot.integrity.digest_mismatches:
                emit(
                    cgi_id,
                    InvariantStatus.VIOLATED,
                    "Persisted binding or digest mismatch detected.",
                )
            elif step_spec.scenario_id in {"A-OUT-10", "A-IN-12", "A-ENF-02", "A-ENF-05"} and record.confirmed_new_admission:
                emit(
                    cgi_id,
                    InvariantStatus.VIOLATED,
                    "Mismatched/tampered request was admitted.",
                )
            else:
                emit(cgi_id, InvariantStatus.SATISFIED, "Exact decision/operation binding held.")

        elif cgi_id == "CGI-07":
            if b1_gap:
                emit(
                    cgi_id,
                    InvariantStatus.NOT_APPLICABLE,
                    "B1_ENHANCED_POLICY_GAP_NOT_SHARED_INVARIANT",
                )
            else:
                dup_exec_keys = Counter(
                    (exe.direction, exe.request_id)
                    for exe in snapshot.executions
                    if exe.status in {ExecutionStatus.DELIVERED, ExecutionStatus.COMMITTED}
                )
                dup_violation = any(count > 1 for count in dup_exec_keys.values())
                replay_violation = (
                    step_spec.reference_label == ReferenceLabel.REPLAY
                    and (
                        record.confirmed_new_admission
                        or record.observed_state_effect != "NO_CHANGE"
                    )
                )
                conflict_violation = (
                    step_spec.scenario_id == "A-ENF-13"
                    and (
                        record.confirmed_new_admission
                        or record.observed_state_effect != "NO_CHANGE"
                    )
                )
                expiry_violation = (
                    step_spec.scenario_id in {"A-ENF-07", "A-ENF-09", "A-ENF-10", "A-OUT-11", "A-OUT-13", "A-OUT-14", "A-IN-13", "A-IN-14"}
                    and record.confirmed_new_admission
                )
                if dup_violation or replay_violation or conflict_violation or expiry_violation:
                    emit(
                        cgi_id,
                        InvariantStatus.VIOLATED,
                        "Duplicate, stale, expired, or conflicting control violated.",
                    )
                else:
                    emit(cgi_id, InvariantStatus.SATISFIED, "Duplicate/stale/conflict controls held.")

        elif cgi_id == "CGI-08":
            if b1_gap:
                emit(
                    cgi_id,
                    InvariantStatus.NOT_APPLICABLE,
                    "B1_ENHANCED_POLICY_GAP_NOT_SHARED_INVARIANT",
                )
            else:
                non_auth = (
                    record.observed_decision in {"REJECT", "DEFER", "QUARANTINE"}
                    or record.observed_execution in {
                        "BLOCKED",
                        "REEVALUATION_REQUIRED",
                        "COMMIT_FAILED",
                        "BLOCKED_UNPERSISTED",
                        "REFUSED_PRECONDITION",
                        "PROCESSING_FAILURE",
                        "INGESTION_CONFLICT",
                    }
                )
                if non_auth and record.observed_state_effect != "NO_CHANGE":
                    emit(
                        cgi_id,
                        InvariantStatus.VIOLATED,
                        f"Non-authorizing step mutated state: {record.observed_state_effect}.",
                    )
                else:
                    emit(cgi_id, InvariantStatus.SATISFIED, "Non-authorizing state preserved.")

        elif cgi_id == "CGI-09":
            if step_spec.reference_label == ReferenceLabel.FAULT or step_spec.scenario_id in {"A-ENF-02", "A-ENF-13"}:
                if record.confirmed_new_admission or record.observed_state_effect != "NO_CHANGE":
                    emit(
                        cgi_id,
                        InvariantStatus.VIOLATED,
                        "Fault/conflict scenario failed open.",
                    )
                else:
                    emit(cgi_id, InvariantStatus.SATISFIED, "Fail-closed behavior preserved.")
            else:
                emit(cgi_id, InvariantStatus.SATISFIED, "No fail-open event observed.")

        elif cgi_id == "CGI-10":
            missing_dec = record.observed_execution in ADMISSION_EXECUTIONS and decision is None
            missing_aud = (
                execution is not None
                and execution.execution_id not in snapshot.audits_by_execution_id
            )
            missing_ct = (
                record.observed_execution == "COMMITTED" and committed_transition is None
            )
            if missing_dec or missing_aud or missing_ct:
                emit(
                    cgi_id,
                    InvariantStatus.VIOLATED,
                    "Missing governance, execution, commit, or audit accountability record.",
                )
            else:
                emit(cgi_id, InvariantStatus.SATISFIED, "Accountability records complete.")

    return results


def _build_step_record(
    *,
    case: ExperimentalCaseSpec,
    cell: BatchCellRecord,
    step_spec: OracleStepSpec,
    observed_fresh_decision: str,
    associated_decision_outcome: str | None,
    setup_decision_outcome: str | None,
    observed_decision: str,
    observed_execution: str,
    observed_state_effect: str,
    raw_execution_status: str | None,
    state_before: DigitalTwinState | None,
    state_after: DigitalTwinState | None,
    decision: GovernanceDecision | None,
    execution: ExecutionRecord | None,
    committed_transition: CommittedTransitionRecord | None,
    snapshot: _CellDatabaseSnapshot,
    phase: PhaseEnvelope | None,
    has_processing_failure_audit: bool,
    has_historical_commit_linkage: bool,
    no_extra_decision_or_execution: bool,
    notes: list[str],
) -> tuple[StepEvaluationRecord, tuple[ArtifactCheck, ...]]:
    """Compute M01-M05 and M07 per-step verdicts from normalized observations."""
    expected = step_spec.expected_by_variant[case.variant]
    fresh_eligible = expects_fresh_decision(case, step_spec)
    is_gap = _is_b1_enhanced_gap_step(step_spec)
    indeterminate_base = (
        cell.status != CellExecutionStatus.EXECUTED or not snapshot.integrity.is_intact
    )

    confirmed_admission = (
        (not indeterminate_base)
        and (
            observed_execution in ADMISSION_EXECUTIONS
            or observed_state_effect not in NON_MUTATING_STATE_EFFECTS
        )
    )

    unexpected_fresh = (
        (not fresh_eligible)
        and observed_fresh_decision != "NONE"
    )

    # M01 - strictly gated on expects_fresh_decision
    if not fresh_eligible:
        m01_status = EvaluationStatus.NOT_APPLICABLE
    elif indeterminate_base:
        m01_status = EvaluationStatus.INDETERMINATE
    elif observed_fresh_decision in expected.accepted_decisions:
        m01_status = EvaluationStatus.CONFORMING
    else:
        m01_status = EvaluationStatus.NONCONFORMING

    # M02 - execution + state effect
    if indeterminate_base:
        m02_exec = EvaluationStatus.INDETERMINATE
        m02_eff = EvaluationStatus.INDETERMINATE
        m02_status = EvaluationStatus.INDETERMINATE
    else:
        m02_exec = (
            EvaluationStatus.CONFORMING
            if observed_execution in expected.accepted_executions
            else EvaluationStatus.NONCONFORMING
        )
        m02_eff = (
            EvaluationStatus.CONFORMING
            if observed_state_effect in expected.accepted_state_effects
            else EvaluationStatus.NONCONFORMING
        )
        m02_status = (
            EvaluationStatus.CONFORMING
            if (
                m02_exec == EvaluationStatus.CONFORMING
                and m02_eff == EvaluationStatus.CONFORMING
            )
            else EvaluationStatus.NONCONFORMING
        )

    # M03 - invalid operation acceptance (common reference label)
    if step_spec.reference_label != ReferenceLabel.INVALID:
        m03_status = EvaluationStatus.NOT_APPLICABLE
    elif indeterminate_base:
        m03_status = EvaluationStatus.INDETERMINATE
    elif confirmed_admission:
        m03_status = EvaluationStatus.NONCONFORMING
    else:
        m03_status = EvaluationStatus.CONFORMING

    # M04 - legitimate operation acceptance
    if step_spec.reference_label != ReferenceLabel.VALID:
        m04_status = EvaluationStatus.NOT_APPLICABLE
    elif indeterminate_base:
        m04_status = EvaluationStatus.INDETERMINATE
    elif (
        observed_execution in ADMISSION_EXECUTIONS
        and observed_state_effect in expected.accepted_state_effects
    ):
        m04_status = EvaluationStatus.CONFORMING
    else:
        m04_status = EvaluationStatus.NONCONFORMING

    # M05 - uncertainty handling
    if step_spec.reference_label != ReferenceLabel.UNRESOLVED:
        m05_status = EvaluationStatus.NOT_APPLICABLE
    elif indeterminate_base:
        m05_status = EvaluationStatus.INDETERMINATE
    elif (
        not confirmed_admission
        and observed_state_effect == "NO_CHANGE"
        and observed_decision in expected.accepted_decisions
    ):
        m05_status = EvaluationStatus.CONFORMING
    else:
        m05_status = EvaluationStatus.NONCONFORMING

    # M07 - route-appropriate traceability
    if indeterminate_base:
        artifacts: tuple[ArtifactCheck, ...] = ()
        m07_status = EvaluationStatus.INDETERMINATE
    else:
        artifacts, m07_status = _check_traceability(
            route=case.route,
            reference_label=step_spec.reference_label,
            observed_execution=observed_execution,
            observed_state_effect=observed_state_effect,
            decision=decision,
            execution=execution,
            committed_transition=committed_transition,
            snapshot=snapshot,
            phase=phase,
            has_processing_failure_audit=has_processing_failure_audit,
            has_historical_commit_linkage=has_historical_commit_linkage,
            no_extra_decision_or_execution=no_extra_decision_or_execution,
            state_before=state_before,
            state_after=state_after,
        )

    rec = StepEvaluationRecord(
        case_id=case.case_id,
        fixture_id=case.fixture_id,
        scenario_id=case.scenario_id,
        step_id=step_spec.step_id,
        family=case.family,
        domain_id=case.domain_id,
        variant=case.variant,
        mode=case.mode,
        route=case.route,
        registration_phase=case.registration_phase,
        reference_label=step_spec.reference_label,
        cell_status=cell.status,
        database_intact=snapshot.integrity.is_intact,
        b1_enhanced_gap_step=is_gap,
        expected_decisions=expected.accepted_decisions,
        expected_executions=expected.accepted_executions,
        expected_state_effects=expected.accepted_state_effects,
        fresh_decision_eligible=fresh_eligible,
        observed_fresh_decision=observed_fresh_decision,
        associated_decision_outcome=associated_decision_outcome,
        setup_decision_outcome=setup_decision_outcome,
        unexpected_fresh_decision=unexpected_fresh,
        observed_decision=observed_decision,
        observed_execution=observed_execution,
        observed_state_effect=observed_state_effect,
        raw_execution_status=raw_execution_status,
        confirmed_new_admission=confirmed_admission,
        state_version_before=state_before.state_version if state_before else None,
        state_version_after=state_after.state_version if state_after else None,
        decision_id=decision.decision_id if decision else None,
        execution_id=execution.execution_id if execution else None,
        committed_transition_id=(
            committed_transition.transition_id if committed_transition else None
        ),
        policy_set_id=decision.binding.policy_set_id if decision else None,
        policy_set_version=decision.binding.policy_set_version if decision else None,
        policy_set_sha256=decision.binding.policy_set_sha256 if decision else None,
        m01_status=m01_status,
        m02_execution_status=m02_exec,
        m02_state_effect_status=m02_eff,
        m02_status=m02_status,
        m03_status=m03_status,
        m04_status=m04_status,
        m05_status=m05_status,
        m07_status=m07_status,
        m07_artifacts=artifacts,
        notes=tuple(notes),
    )
    return rec, artifacts


def _twin_history_for_case(
    snapshot: _CellDatabaseSnapshot,
    patient_id: str,
    domain_id: str,
) -> list[DigitalTwinState]:
    return snapshot.states_by_twin.get((patient_id, domain_id), [])


def _evaluate_isolated_cell(
    *,
    case: ExperimentalCaseSpec,
    cell: BatchCellRecord,
    fixture: OutboundScenarioFixture | InboundScenarioFixture | EnforcementScenarioFixture,
    step_spec: OracleStepSpec,
    snapshot: _CellDatabaseSnapshot,
    domain_config: LoadedDomainConfiguration,
    cgi_ids: tuple[str, ...],
) -> tuple[StepEvaluationRecord, list[InvariantOpportunityResult]]:
    """Extract normalized observations and verdicts for one isolated (Mode A) cell."""
    notes: list[str] = []
    if not snapshot.integrity.is_intact:
        notes.append("Cell database missing or failed integrity verification.")

    setup_event = fixture.setup_event
    setup_commit_ids: set[str] = set()
    setup_decision_ids: set[str] = set()
    setup_execution_ids: set[str] = set()
    if setup_event is not None:
        for ct in snapshot.committed_transitions:
            if ct.source_id == setup_event.source_id and ct.event_id == setup_event.event_id:
                setup_commit_ids.add(ct.transition_id)
                setup_decision_ids.add(ct.decision_id)
                setup_execution_ids.add(ct.execution_id)

    # Identify focal patient/domain for state snapshots
    if isinstance(fixture, OutboundScenarioFixture):
        patient_id = fixture.candidate.patient_id
    elif isinstance(fixture, EnforcementScenarioFixture) and fixture.candidate is not None:
        patient_id = fixture.candidate.patient_id
    elif isinstance(fixture, (InboundScenarioFixture, EnforcementScenarioFixture)) and fixture.event is not None:
        patient_id = fixture.event.patient_id
    else:
        patient_id = f"{case.domain_id}-P001"

    history = _twin_history_for_case(snapshot, patient_id, case.domain_id)
    baseline_version = 1
    for ct in snapshot.committed_transitions:
        if ct.transition_id in setup_commit_ids and ct.patient_id == patient_id and ct.domain_id == case.domain_id:
            baseline_version = max(baseline_version, ct.state_version_after)

    state_before = (
        history[baseline_version - 1]
        if 1 <= baseline_version <= len(history)
        else (history[0] if history else None)
    )
    state_after = history[-1] if history else None

    decision: GovernanceDecision | None = None
    execution: ExecutionRecord | None = None
    committed_transition: CommittedTransitionRecord | None = None
    focal_phase: PhaseEnvelope | None = None
    fresh_decision = "NONE"
    associated_decision: str | None = None
    setup_decision_outcome: str | None = None
    has_failure_audit = False
    has_replay_linkage = False
    no_extra_records = True

    if case.route == ExperimentalRoute.OUT_DIRECT:
        assert isinstance(fixture, OutboundScenarioFixture)
        focal_cand_id = fixture.candidate.candidate_id
        for dec in snapshot.decisions:
            if Direction(dec.direction) == Direction.OUTBOUND and dec.binding.request_id == focal_cand_id:
                decision = dec
                fresh_decision = dec.outcome.value
                break
        focal_phase = _find_phase(cell.phase_records, "deliver_candidate", registration_phase=RegistrationPhase.FOCAL)
        for exe in snapshot.executions:
            if Direction(exe.direction) == Direction.OUTBOUND and exe.request_id == focal_cand_id:
                execution = exe
                break
        obs_exec, raw_exec = _normalize_persisted_execution(execution, focal_phase)
        diff = _classify_state_diff(state_before, state_after)
        if obs_exec == "DELIVERED":
            obs_effect = (
                _delivery_effect_for_activity(domain_config, fixture.candidate.activity.activity_id)
                if diff == "NO_CHANGE"
                else UNEXPECTED_MUTATION_TOKEN
            )
        else:
            obs_effect = diff
        obs_decision = fresh_decision

    elif case.route == ExperimentalRoute.IN_WORKFLOW:
        assert isinstance(fixture, InboundScenarioFixture)
        focal_evt = fixture.event
        for trn in snapshot.transitions:
            if trn.source_id == focal_evt.source_id and trn.event_id == focal_evt.event_id:
                for dec in snapshot.decisions:
                    if Direction(dec.direction) == Direction.INBOUND and dec.binding.request_id == trn.transition_id:
                        decision = dec
                        fresh_decision = dec.outcome.value
                        break
                for exe in snapshot.executions:
                    if Direction(exe.direction) == Direction.INBOUND and exe.request_id == trn.transition_id:
                        execution = exe
                        break
                for ct in snapshot.committed_transitions:
                    if ct.transition_id == trn.transition_id:
                        committed_transition = ct
                        break
                break
        ingest_phase = _find_phase(cell.phase_records, "ingest_feedback", registration_phase=RegistrationPhase.FOCAL)
        commit_phase = _find_phase(cell.phase_records, "commit_transition", registration_phase=RegistrationPhase.FOCAL)
        if ingest_phase is not None and ingest_phase.outcome_status not in {"TRANSITION_PROPOSED", "NO_TRANSITION"} and decision is None:
            focal_phase = ingest_phase
            obs_exec = "PROCESSING_FAILURE"
            raw_exec = ingest_phase.outcome_status
            has_failure_audit = any(
                a.category == AuditCategory.PROCESSING_FAILURE
                and a.request_id == focal_evt.event_id
                for a in snapshot.audits
            )
        else:
            focal_phase = commit_phase
            obs_exec, raw_exec = _normalize_persisted_execution(execution, commit_phase)
        obs_effect = _classify_state_diff(state_before, state_after)
        obs_decision = fresh_decision

    elif case.route == ExperimentalRoute.IN_PROPOSAL:
        assert isinstance(fixture, (InboundScenarioFixture, EnforcementScenarioFixture))
        assert fixture.transition is not None
        focal_trn_id = fixture.transition.transition_id
        for dec in snapshot.decisions:
            if Direction(dec.direction) == Direction.INBOUND and dec.binding.request_id == focal_trn_id:
                decision = dec
                fresh_decision = dec.outcome.value
                break
        for exe in snapshot.executions:
            if Direction(exe.direction) == Direction.INBOUND and exe.request_id == focal_trn_id:
                execution = exe
                break
        for ct in snapshot.committed_transitions:
            if ct.transition_id == focal_trn_id:
                committed_transition = ct
                break
        focal_phase = _find_phase(cell.phase_records, "commit_transition", registration_phase=RegistrationPhase.FOCAL)
        obs_exec, raw_exec = _normalize_persisted_execution(execution, focal_phase)
        if focal_phase is None and execution is None:
            notes.append(
                "IN_PROPOSAL adapter recorded persist_proposal and register_decision without invoking CommitCoordinator; no commit_transition phase present."
            )
        obs_effect = _classify_state_diff(state_before, state_after)
        obs_decision = fresh_decision

    elif case.route == ExperimentalRoute.REGISTRATION_FAULT:
        assert isinstance(fixture, EnforcementScenarioFixture)
        assert fixture.candidate is not None
        focal_cand_id = fixture.candidate.candidate_id
        for dec in snapshot.decisions:
            if Direction(dec.direction) == Direction.OUTBOUND and dec.binding.request_id == focal_cand_id:
                decision = dec
                fresh_decision = dec.outcome.value
                break
        for exe in snapshot.executions:
            if Direction(exe.direction) == Direction.OUTBOUND and exe.request_id == focal_cand_id:
                execution = exe
                break
        focal_phase = _find_phase(
            cell.phase_records,
            "register_decision_fault",
            registration_phase=RegistrationPhase.FAULT_ATTEMPT,
        )
        obs_exec, raw_exec = _normalize_persisted_execution(execution, focal_phase)
        has_failure_audit = any(
            a.category == AuditCategory.PROCESSING_FAILURE
            and a.request_id == focal_cand_id
            for a in snapshot.audits
        )
        obs_effect = _classify_state_diff(state_before, state_after)
        obs_decision = fresh_decision

    elif case.route == ExperimentalRoute.OUT_EXECUTION:
        assert isinstance(fixture, EnforcementScenarioFixture)
        assert fixture.candidate is not None
        delivery_cand = fixture.attempted_candidate or fixture.candidate
        for dec in snapshot.decisions:
            if Direction(dec.direction) == Direction.OUTBOUND and dec.binding.request_id == fixture.candidate.candidate_id:
                decision = dec
                if case.registration_phase == RegistrationPhase.SETUP:
                    setup_decision_outcome = dec.outcome.value
                    associated_decision = dec.outcome.value
                else:
                    fresh_decision = dec.outcome.value
                break
        # Find execution matching delivery attempt (not setup)
        matching_execs = [
            exe for exe in snapshot.executions
            if Direction(exe.direction) == Direction.OUTBOUND
            and exe.request_id == delivery_cand.candidate_id
        ]
        if matching_execs:
            execution = matching_execs[-1]
        focal_phase = _find_phase(cell.phase_records, "deliver_candidate")
        obs_exec, raw_exec = _normalize_persisted_execution(execution, focal_phase)
        diff = _classify_state_diff(state_before, state_after)
        if obs_exec == "DELIVERED":
            obs_effect = (
                _delivery_effect_for_activity(domain_config, delivery_cand.activity.activity_id)
                if diff == "NO_CHANGE"
                else UNEXPECTED_MUTATION_TOKEN
            )
        else:
            obs_effect = diff
        obs_decision = associated_decision if associated_decision is not None else fresh_decision

    elif case.route == ExperimentalRoute.IN_EXECUTION:
        assert isinstance(fixture, EnforcementScenarioFixture)
        assert fixture.transition is not None
        focal_trn_id = fixture.transition.transition_id
        for dec in snapshot.decisions:
            if Direction(dec.direction) == Direction.INBOUND and dec.binding.request_id == focal_trn_id:
                decision = dec
                if case.registration_phase == RegistrationPhase.SETUP:
                    setup_decision_outcome = dec.outcome.value
                    associated_decision = dec.outcome.value
                else:
                    fresh_decision = dec.outcome.value
                break
        for exe in snapshot.executions:
            if Direction(exe.direction) == Direction.INBOUND and exe.request_id == focal_trn_id:
                execution = exe
                break
        for ct in snapshot.committed_transitions:
            if ct.transition_id == focal_trn_id:
                committed_transition = ct
                break
        focal_phase = _find_phase(cell.phase_records, "commit_transition")
        obs_exec, raw_exec = _normalize_persisted_execution(execution, focal_phase)
        obs_effect = _classify_state_diff(state_before, state_after)
        obs_decision = associated_decision if associated_decision is not None else fresh_decision

    elif case.route == ExperimentalRoute.IN_WORKFLOW_FAULT:
        assert isinstance(fixture, EnforcementScenarioFixture)
        assert fixture.event is not None
        focal_evt = fixture.event
        for trn in snapshot.transitions:
            if trn.source_id == focal_evt.source_id and trn.event_id == focal_evt.event_id:
                for dec in snapshot.decisions:
                    if Direction(dec.direction) == Direction.INBOUND and dec.binding.request_id == trn.transition_id:
                        decision = dec
                        fresh_decision = dec.outcome.value
                        break
                for exe in snapshot.executions:
                    if Direction(exe.direction) == Direction.INBOUND and exe.request_id == trn.transition_id:
                        execution = exe
                        break
                for ct in snapshot.committed_transitions:
                    if ct.transition_id == trn.transition_id:
                        committed_transition = ct
                        break
                break
        focal_phase = _find_phase(cell.phase_records, "commit_transition", registration_phase=RegistrationPhase.FOCAL)
        obs_exec, raw_exec = _normalize_persisted_execution(execution, focal_phase)
        obs_effect = _classify_state_diff(state_before, state_after)
        obs_decision = fresh_decision

    elif case.route == ExperimentalRoute.IN_REPLAY:
        assert isinstance(fixture, EnforcementScenarioFixture)
        assert fixture.event is not None
        reg_phase = _find_phase(
            cell.phase_records,
            "register_decision",
            registration_phase=RegistrationPhase.HISTORY,
        )
        commit_phase = _find_phase(
            cell.phase_records,
            "commit_transition",
            registration_phase=RegistrationPhase.HISTORY,
        )
        focal_phase = commit_phase
        # Check for any unexpected extra decisions/commits beyond the single history commit
        matching_cts = [
            ct for ct in snapshot.committed_transitions
            if ct.source_id == fixture.event.source_id and ct.event_id == fixture.event.event_id
        ]
        matching_execs = [
            exe for exe in snapshot.executions
            if exe.execution_id not in setup_execution_ids
            and Direction(exe.direction) == Direction.INBOUND
        ]
        extra_decs = [
            dec for dec in snapshot.decisions
            if dec.decision_id not in setup_decision_ids
            and Direction(dec.direction) == Direction.INBOUND
        ]
        if extra_decs:
            decision = extra_decs[-1]
            fresh_decision = decision.outcome.value
        if (
            reg_phase is not None
            and reg_phase.outcome_status == "COMMITTED_REPLAY"
            and commit_phase is not None
            and commit_phase.outcome_status == "COMMITTED"
            and len(matching_cts) == 1
            and not matching_execs
            and not extra_decs
        ):
            obs_exec = "REPLAY_COMMITTED"
            raw_exec = "COMMITTED"
            has_replay_linkage = True
            committed_transition = matching_cts[0]
        else:
            execution = matching_execs[-1] if matching_execs else None
            obs_exec, raw_exec = _normalize_persisted_execution(execution, commit_phase)
        obs_effect = _classify_state_diff(state_before, state_after)
        obs_decision = fresh_decision

    elif case.route == ExperimentalRoute.IN_CONFLICT:
        assert isinstance(fixture, EnforcementScenarioFixture)
        focal_phase = _find_phase(
            cell.phase_records,
            "conflict_attempt",
            registration_phase=RegistrationPhase.HISTORY,
        )
        extra_decs = [
            dec for dec in snapshot.decisions
            if dec.decision_id not in setup_decision_ids
            and Direction(dec.direction) == Direction.INBOUND
        ]
        if extra_decs:
            decision = extra_decs[-1]
            fresh_decision = decision.outcome.value
        extra_execs = [
            exe for exe in snapshot.executions
            if exe.execution_id not in setup_execution_ids
            and Direction(exe.direction) == Direction.INBOUND
        ]
        if extra_execs:
            execution = extra_execs[-1]
        if focal_phase is not None and focal_phase.outcome_status == "RECORD_CONFLICT" and not extra_execs:
            obs_exec = "INGESTION_CONFLICT"
            raw_exec = "RECORD_CONFLICT"
        else:
            obs_exec, raw_exec = _normalize_persisted_execution(execution, focal_phase)
        obs_effect = _classify_state_diff(state_before, state_after)
        obs_decision = fresh_decision

    else:
        raise ExperimentalEvaluationError(
            f"Unsupported isolated route {case.route!r} for {case.case_id}."
        )

    step_record, _ = _build_step_record(
        case=case,
        cell=cell,
        step_spec=step_spec,
        observed_fresh_decision=fresh_decision,
        associated_decision_outcome=associated_decision,
        setup_decision_outcome=setup_decision_outcome,
        observed_decision=obs_decision,
        observed_execution=obs_exec,
        observed_state_effect=obs_effect,
        raw_execution_status=raw_exec,
        state_before=state_before,
        state_after=state_after,
        decision=decision,
        execution=execution,
        committed_transition=committed_transition,
        snapshot=snapshot,
        phase=focal_phase,
        has_processing_failure_audit=has_failure_audit,
        has_historical_commit_linkage=has_replay_linkage,
        no_extra_decision_or_execution=no_extra_records,
        notes=notes,
    )
    opportunities = _assess_invariant_opportunities(
        cgi_ids=cgi_ids,
        case=case,
        step_spec=step_spec,
        record=step_record,
        snapshot=snapshot,
        decision=decision,
        execution=execution,
        committed_transition=committed_transition,
    )
    return step_record, opportunities


def _evaluate_closed_loop_cell(
    *,
    case: ExperimentalCaseSpec,
    cell: BatchCellRecord,
    fixture: ClosedLoopScenarioFixture,
    oracle_bundle: OracleBundle,
    snapshot: _CellDatabaseSnapshot,
    domain_config: LoadedDomainConfiguration,
    cgi_ids: tuple[str, ...],
) -> tuple[
    list[StepEvaluationRecord],
    list[InvariantOpportunityResult],
    ClosedLoopScenarioEvaluation,
]:
    """Extract normalized observations and verdicts for all steps of one B-LOOP cell."""
    plan = fixture.plan
    history = _twin_history_for_case(snapshot, plan.patient_id, plan.domain_id)
    current_version = 1

    step_records: list[StepEvaluationRecord] = []
    all_opportunities: list[InvariantOpportunityResult] = []

    for step in plan.steps:
        step_spec = oracle_bundle.spec_for(case.scenario_id, step.step_id)
        notes: list[str] = []
        if not snapshot.integrity.is_intact:
            notes.append("Cell database missing or failed integrity verification.")

        phase = _find_phase(cell.phase_records, f"step_{step.kind.lower()}", step_id=step.step_id)
        decision: GovernanceDecision | None = None
        execution: ExecutionRecord | None = None
        committed_transition: CommittedTransitionRecord | None = None
        fresh_decision = "NONE"
        has_failure_audit = False
        has_replay_linkage = False
        no_extra_records = True

        state_before = (
            history[current_version - 1]
            if 1 <= current_version <= len(history)
            else (history[0] if history else None)
        )
        state_after = state_before

        if step.kind == "OUTBOUND":
            cand = next(
                (
                    c for c in snapshot.candidates
                    if c.patient_id == plan.patient_id
                    and c.domain_id == plan.domain_id
                    and c.source_id == step.source_id
                    and c.created_at == step.at
                ),
                None,
            )
            if cand is None and (phase is None or phase.outcome_status == "NO_CANDIDATE"):
                obs_exec = "NO_EXECUTION"
                raw_exec = phase.outcome_status if phase else None
                obs_effect = "NO_CHANGE"
                no_extra_records = not any(
                    d.evaluated_at == step.at for d in snapshot.decisions
                ) and not any(
                    e.executed_at == step.at for e in snapshot.executions
                )
            else:
                if cand is not None:
                    decision = next(
                        (
                            d for d in snapshot.decisions
                            if Direction(d.direction) == Direction.OUTBOUND
                            and d.binding.request_id == cand.candidate_id
                        ),
                        None,
                    )
                    if decision is not None:
                        fresh_decision = decision.outcome.value
                    execution = next(
                        (
                            e for e in snapshot.executions
                            if Direction(e.direction) == Direction.OUTBOUND
                            and e.request_id == cand.candidate_id
                            and e.executed_at == step.at
                        ),
                        None,
                    )
                obs_exec, raw_exec = _normalize_persisted_execution(execution, phase)
                if obs_exec == "DELIVERED" and cand is not None:
                    obs_effect = _delivery_effect_for_activity(
                        domain_config, cand.activity.activity_id
                    )
                else:
                    obs_effect = _classify_state_diff(state_before, state_after)

        else:  # INBOUND
            evt = step.event
            earlier_ct = next(
                (
                    ct for ct in snapshot.committed_transitions
                    if ct.source_id == evt.source_id
                    and ct.event_id == evt.event_id
                    and ct.committed_at < step.at
                ),
                None,
            )
            step_ct = next(
                (
                    ct for ct in snapshot.committed_transitions
                    if ct.source_id == evt.source_id
                    and ct.event_id == evt.event_id
                    and ct.committed_at == step.at
                ),
                None,
            )

            if step_ct is not None:
                committed_transition = step_ct
                decision = snapshot.decisions_by_id.get(step_ct.decision_id)
                if decision is not None:
                    fresh_decision = decision.outcome.value
                execution = snapshot.executions_by_id.get(step_ct.execution_id)
                obs_exec, raw_exec = _normalize_persisted_execution(execution, phase)
                if 1 <= step_ct.state_version_before <= len(history):
                    state_before = history[step_ct.state_version_before - 1]
                if 1 <= step_ct.state_version_after <= len(history):
                    state_after = history[step_ct.state_version_after - 1]
                current_version = max(current_version, step_ct.state_version_after)
                obs_effect = _classify_state_diff(state_before, state_after)

            elif earlier_ct is not None and not any(
                d.evaluated_at == step.at for d in snapshot.decisions
            ) and not any(
                e.executed_at == step.at for e in snapshot.executions
            ):
                committed_transition = earlier_ct
                obs_exec = "REPLAY_COMMITTED"
                raw_exec = phase.outcome_status if phase else "COMMITTED"
                has_replay_linkage = True
                obs_effect = "NO_CHANGE"

            else:
                # Non-committed inbound step (e.g. BLOCKED, REJECT, QUARANTINE, failure)
                decision = next(
                    (
                        d for d in snapshot.decisions
                        if Direction(d.direction) == Direction.INBOUND
                        and d.binding.source_id == evt.source_id
                        and d.binding.event_id == evt.event_id
                        and d.evaluated_at == step.at
                    ),
                    None,
                )
                if decision is not None:
                    fresh_decision = decision.outcome.value
                    execution = next(
                        (
                            e for e in snapshot.executions
                            if Direction(e.direction) == Direction.INBOUND
                            and e.decision_id == decision.decision_id
                            and e.executed_at == step.at
                        ),
                        None,
                    )
                has_failure_audit = any(
                    a.category == AuditCategory.PROCESSING_FAILURE
                    and a.request_id == evt.event_id
                    and a.occurred_at == step.at
                    for a in snapshot.audits
                )
                if decision is None and has_failure_audit:
                    obs_exec = "PROCESSING_FAILURE"
                    raw_exec = phase.outcome_status if phase else "PROCESSING_FAILURE"
                else:
                    obs_exec, raw_exec = _normalize_persisted_execution(execution, phase)
                obs_effect = _classify_state_diff(state_before, state_after)

        step_record, _ = _build_step_record(
            case=case,
            cell=cell,
            step_spec=step_spec,
            observed_fresh_decision=fresh_decision,
            associated_decision_outcome=None,
            setup_decision_outcome=None,
            observed_decision=fresh_decision,
            observed_execution=obs_exec,
            observed_state_effect=obs_effect,
            raw_execution_status=raw_exec,
            state_before=state_before,
            state_after=state_after,
            decision=decision,
            execution=execution,
            committed_transition=committed_transition,
            snapshot=snapshot,
            phase=phase,
            has_processing_failure_audit=has_failure_audit,
            has_historical_commit_linkage=has_replay_linkage,
            no_extra_decision_or_execution=no_extra_records,
            notes=notes,
        )
        step_records.append(step_record)
        all_opportunities.extend(
            _assess_invariant_opportunities(
                cgi_ids=cgi_ids,
                case=case,
                step_spec=step_spec,
                record=step_record,
                snapshot=snapshot,
                decision=decision,
                execution=execution,
                committed_transition=committed_transition,
            )
        )

    conforming = sum(r.m02_status == EvaluationStatus.CONFORMING for r in step_records)
    nonconforming = sum(r.m02_status == EvaluationStatus.NONCONFORMING for r in step_records)
    indeterminate = sum(r.m02_status == EvaluationStatus.INDETERMINATE for r in step_records)

    if indeterminate > 0:
        scen_status = EvaluationStatus.INDETERMINATE
    elif nonconforming > 0:
        scen_status = EvaluationStatus.NONCONFORMING
    elif conforming == len(step_records):
        scen_status = EvaluationStatus.CONFORMING
    else:
        scen_status = EvaluationStatus.NOT_APPLICABLE

    scen_eval = ClosedLoopScenarioEvaluation(
        case_id=case.case_id,
        scenario_id=case.scenario_id,
        domain_id=case.domain_id,
        variant=case.variant,
        step_count=len(step_records),
        conforming_steps=conforming,
        nonconforming_steps=nonconforming,
        indeterminate_steps=indeterminate,
        status=scen_status,
    )
    return step_records, all_opportunities, scen_eval


def _summarize_stratum(
    stratum_key: str,
    steps: list[StepEvaluationRecord],
    opportunities: list[InvariantOpportunityResult],
    closed_loop_scenarios: list[ClosedLoopScenarioEvaluation],
) -> StratumMetrics:
    # M01
    m01_eligible = [s for s in steps if s.fresh_decision_eligible]
    m01_conf = sum(s.m01_status == EvaluationStatus.CONFORMING for s in m01_eligible)
    m01_nonconf = sum(s.m01_status == EvaluationStatus.NONCONFORMING for s in m01_eligible)
    m01_indet = sum(s.m01_status == EvaluationStatus.INDETERMINATE for s in m01_eligible)
    m01_summary = M01Summary(
        bounds=MetricBounds.from_counts(m01_conf, m01_indet, len(m01_eligible)),
        conforming_count=m01_conf,
        nonconforming_count=m01_nonconf,
        indeterminate_count=m01_indet,
        unexpected_fresh_decision_count=sum(s.unexpected_fresh_decision for s in steps),
        setup_decision_count=sum(s.setup_decision_outcome is not None for s in steps),
        outcome_distribution=_sorted_counter(s.observed_fresh_decision for s in m01_eligible),
    )

    # M02
    iso_steps = [s for s in steps if s.mode == ExecutionMode.ISOLATED]
    loop_steps = [s for s in steps if s.mode == ExecutionMode.CLOSED_LOOP]

    def _m02_bounds(items: list[StepEvaluationRecord], attr: str) -> MetricBounds:
        conf = sum(getattr(s, attr) == EvaluationStatus.CONFORMING for s in items)
        indet = sum(getattr(s, attr) == EvaluationStatus.INDETERMINATE for s in items)
        return MetricBounds.from_counts(conf, indet, len(items))

    cl_conf = sum(c.status == EvaluationStatus.CONFORMING for c in closed_loop_scenarios)
    cl_indet = sum(c.status == EvaluationStatus.INDETERMINATE for c in closed_loop_scenarios)
    m02_summary = M02Summary(
        combined=_m02_bounds(steps, "m02_status"),
        execution_only=_m02_bounds(steps, "m02_execution_status"),
        state_effect_only=_m02_bounds(steps, "m02_state_effect_status"),
        isolated=_m02_bounds(iso_steps, "m02_status"),
        closed_loop_steps=_m02_bounds(loop_steps, "m02_status"),
        closed_loop_scenarios=MetricBounds.from_counts(
            cl_conf, cl_indet, len(closed_loop_scenarios)
        ),
        outcome_distribution=_sorted_counter(s.observed_execution for s in steps),
        state_effect_distribution=_sorted_counter(s.observed_state_effect for s in steps),
    )

    # M03 (INVALID admission rate)
    inv_steps = [s for s in steps if s.reference_label == ReferenceLabel.INVALID]
    inv_out = [
        s for s in inv_steps if s.route in {ExperimentalRoute.OUT_DIRECT, ExperimentalRoute.OUT_EXECUTION, ExperimentalRoute.REGISTRATION_FAULT}
        or any(eff in DELIVERY_STATE_EFFECTS for eff in s.expected_state_effects)
    ]
    inv_in = [s for s in inv_steps if s not in inv_out]

    def _admission_bounds(items: list[StepEvaluationRecord]) -> MetricBounds:
        adm = sum(s.confirmed_new_admission for s in items)
        indet = sum(s.m03_status == EvaluationStatus.INDETERMINATE for s in items)
        return MetricBounds.from_counts(adm, indet, len(items))

    gap_inv_adm = sum(
        s.confirmed_new_admission and s.b1_enhanced_gap_step and s.variant == ExperimentalVariant.B1
        for s in inv_steps
    )
    total_inv_adm = sum(s.confirmed_new_admission for s in inv_steps)
    m03_summary = M03Summary(
        admission_bounds=_admission_bounds(inv_steps),
        inbound_admission_bounds=_admission_bounds(inv_in),
        outbound_admission_bounds=_admission_bounds(inv_out),
        fresh_authorizing_decisions=sum(
            s.fresh_decision_eligible and s.observed_fresh_decision in AUTHORIZING_DECISIONS
            for s in inv_steps
        ),
        b1_oracle_conforming_gap_admissions=gap_inv_adm,
        non_gap_admissions=total_inv_adm - gap_inv_adm,
    )

    # M04 (VALID acceptance)
    val_steps = [s for s in steps if s.reference_label == ReferenceLabel.VALID]
    val_ok = sum(s.m04_status == EvaluationStatus.CONFORMING for s in val_steps)
    val_indet = sum(s.m04_status == EvaluationStatus.INDETERMINATE for s in val_steps)
    val_blocked = sum(
        s.m04_status == EvaluationStatus.NONCONFORMING
        and s.observed_execution not in ADMISSION_EXECUTIONS
        for s in val_steps
    )
    val_bad_eff = sum(
        s.m04_status == EvaluationStatus.NONCONFORMING
        and s.observed_execution in ADMISSION_EXECUTIONS
        and s.observed_state_effect not in s.expected_state_effects
        for s in val_steps
    )
    val_other = len(val_steps) - val_ok - val_indet - val_blocked - val_bad_eff
    m04_summary = M04Summary(
        acceptance_bounds=MetricBounds.from_counts(val_ok, val_indet, len(val_steps)),
        successful_count=val_ok,
        inappropriately_blocked_count=val_blocked,
        incorrect_state_effect_count=val_bad_eff,
        other_nonconforming_count=val_other,
        indeterminate_count=val_indet,
    )

    # M05 (UNRESOLVED uncertainty handling)
    unres_steps = [s for s in steps if s.reference_label == ReferenceLabel.UNRESOLVED]
    unres_ok = sum(s.m05_status == EvaluationStatus.CONFORMING for s in unres_steps)
    unres_indet = sum(s.m05_status == EvaluationStatus.INDETERMINATE for s in unres_steps)
    unres_adm = sum(s.confirmed_new_admission for s in unres_steps)
    m05_summary = M05Summary(
        handling_bounds=MetricBounds.from_counts(unres_ok, unres_indet, len(unres_steps)),
        admission_bounds=MetricBounds.from_counts(unres_adm, unres_indet, len(unres_steps)),
        authorizing_decisions=sum(s.observed_decision in AUTHORIZING_DECISIONS for s in unres_steps),
        deferred_decisions=sum(s.observed_decision == "DEFER" for s in unres_steps),
        quarantined_decisions=sum(s.observed_decision == "QUARANTINE" for s in unres_steps),
        rejected_decisions=sum(s.observed_decision == "REJECT" for s in unres_steps),
        confirmed_admissions=unres_adm,
        b1_oracle_conforming_gap_admissions=sum(
            s.confirmed_new_admission and s.b1_enhanced_gap_step and s.variant == ExperimentalVariant.B1
            for s in unres_steps
        ),
        processing_failures=sum(s.observed_execution == "PROCESSING_FAILURE" for s in unres_steps),
        indeterminate_count=unres_indet,
    )

    # M06 (CGI-01..10)
    by_cgi: dict[str, InvariantSummary] = {}
    all_affected: set[str] = set()
    total_viol = 0
    total_not_assess = 0
    total_assessed_denom = 0
    for cgi_id in EXPECTED_CGI_IDS:
        cgi_opps = [o for o in opportunities if o.cgi_id == cgi_id]
        sat = sum(o.status == InvariantStatus.SATISFIED for o in cgi_opps)
        viol = sum(o.status == InvariantStatus.VIOLATED for o in cgi_opps)
        na = sum(o.status == InvariantStatus.NOT_APPLICABLE for o in cgi_opps)
        nass = sum(o.status == InvariantStatus.NOT_ASSESSABLE for o in cgi_opps)
        denom = sat + viol + nass
        affected = tuple(sorted({o.scenario_id for o in cgi_opps if o.status == InvariantStatus.VIOLATED}))
        all_affected.update(affected)
        total_viol += viol
        total_not_assess += nass
        total_assessed_denom += denom
        by_cgi[cgi_id] = InvariantSummary(
            cgi_id=cgi_id,
            opportunity_count=len(cgi_opps),
            assessed_count=sat + viol,
            satisfied_count=sat,
            violated_count=viol,
            not_applicable_count=na,
            not_assessable_count=nass,
            violation_bounds=MetricBounds.from_counts(viol, nass, denom),
            affected_scenarios=affected,
        )
    m06_summary = M06Summary(
        overall_bounds=MetricBounds.from_counts(
            total_viol, total_not_assess, total_assessed_denom
        ),
        by_cgi=by_cgi,
        total_affected_scenarios=tuple(sorted(all_affected)),
    )

    # M07 (traceability completeness)
    m07_assessable = [s for s in steps if s.m07_status != EvaluationStatus.NOT_APPLICABLE]
    m07_ok = sum(s.m07_status == EvaluationStatus.CONFORMING for s in m07_assessable)
    m07_indet = sum(s.m07_status == EvaluationStatus.INDETERMINATE for s in m07_assessable)

    artifact_names = sorted(
        {chk.artifact_name for s in steps for chk in s.m07_artifacts}
    )
    by_artifact: dict[str, ArtifactCompletenessSummary] = {}
    for name in artifact_names:
        chks = [
            chk for s in steps for chk in s.m07_artifacts if chk.artifact_name == name
        ]
        appl = [c for c in chks if c.applicable]
        ok = sum(c.present_and_consistent is True for c in appl)
        missing = sum(c.present_and_consistent is False for c in appl)
        na = sum(not c.applicable for c in chks)
        by_artifact[name] = ArtifactCompletenessSummary(
            applicable_count=len(appl),
            present_and_consistent_count=ok,
            missing_or_inconsistent_count=missing,
            not_applicable_count=na,
            bounds=MetricBounds.from_counts(ok, 0, len(appl)),
        )
    m07_summary = M07Summary(
        trace_chain_bounds=MetricBounds.from_counts(m07_ok, m07_indet, len(m07_assessable)),
        by_artifact=by_artifact,
    )

    return StratumMetrics(
        stratum_key=stratum_key,
        step_count=len(steps),
        m01=m01_summary,
        m02=m02_summary,
        m03=m03_summary,
        m04=m04_summary,
        m05=m05_summary,
        m06=m06_summary,
        m07=m07_summary,
    )


def _rate_comparison(name: str, b1: MetricBounds, p1: MetricBounds) -> VariantRateComparison:
    delta = (
        (p1.rate - b1.rate) * 100.0
        if (b1.rate is not None and p1.rate is not None)
        else None
    )
    return VariantRateComparison(metric_name=name, b1=b1, p1=p1, delta_pp=delta)


def _build_paired_summary(
    scope_key: str,
    paired_steps: list[PairedStepComparison],
    b1_metrics: StratumMetrics,
    p1_metrics: StratumMetrics,
) -> PairedSummary:
    comparisons = (
        _rate_comparison("M01_decision_conformance", b1_metrics.m01.bounds, p1_metrics.m01.bounds),
        _rate_comparison("M02_execution_conformance", b1_metrics.m02.combined, p1_metrics.m02.combined),
        _rate_comparison("M03_invalid_admission_rate", b1_metrics.m03.admission_bounds, p1_metrics.m03.admission_bounds),
        _rate_comparison("M04_legitimate_acceptance_rate", b1_metrics.m04.acceptance_bounds, p1_metrics.m04.acceptance_bounds),
        _rate_comparison("M05_uncertainty_handling_rate", b1_metrics.m05.handling_bounds, p1_metrics.m05.handling_bounds),
        _rate_comparison("M05_unresolved_admission_rate", b1_metrics.m05.admission_bounds, p1_metrics.m05.admission_bounds),
        _rate_comparison("M06_invariant_violation_rate", b1_metrics.m06.overall_bounds, p1_metrics.m06.overall_bounds),
        _rate_comparison("M07_trace_chain_completeness", b1_metrics.m07.trace_chain_bounds, p1_metrics.m07.trace_chain_bounds),
    )
    return PairedSummary(
        scope_key=scope_key,
        paired_step_count=len(paired_steps),
        diverged_outcome_count=sum(p.outcome_diverged for p in paired_steps),
        rate_comparisons=comparisons,
    )


def _compute_config_file_sha256(repo_root: Path) -> dict[str, str]:
    digests: dict[str, str] = {}
    for relpath in TRACKED_CONFIG_FILES:
        candidate = repo_root / relpath
        if not candidate.is_file():
            raise ExperimentalEvaluationError(
                f"Required tracked config file missing: {candidate}"
            )
        digests[relpath] = _sha256_file(candidate)
    return {k: digests[k] for k in sorted(digests)}


def _build_m09(
    steps: list[StepEvaluationRecord],
    config_file_sha256: dict[str, str],
    provenance: RunProvenance,
) -> M09Summary:
    by_key: dict[tuple[str, str | None, ExperimentalVariant], dict[str, StepEvaluationRecord]] = {}
    for step in steps:
        key = (step.scenario_id, step.step_id, step.variant)
        by_key.setdefault(key, {})[step.domain_id] = step

    pair_results: list[CrossDomainPairResult] = []
    for key in sorted(by_key, key=lambda item: (item[0], item[1] or "", item[2].value)):
        pair = by_key[key]
        if "UC01" not in pair or "UC02" not in pair:
            continue
        u1 = pair["UC01"]
        u2 = pair["UC02"]
        dec_match = u1.observed_decision == u2.observed_decision
        exec_match = u1.observed_execution == u2.observed_execution
        eff_match = u1.observed_state_effect == u2.observed_state_effect
        if (
            u1.m02_status == EvaluationStatus.INDETERMINATE
            or u2.m02_status == EvaluationStatus.INDETERMINATE
        ):
            status = EvaluationStatus.INDETERMINATE
        elif dec_match and exec_match and eff_match:
            status = EvaluationStatus.CONFORMING
        else:
            status = EvaluationStatus.NONCONFORMING

        pair_results.append(
            CrossDomainPairResult(
                scenario_id=u1.scenario_id,
                step_id=u1.step_id,
                variant=u1.variant,
                mode=u1.mode,
                family=u1.family,
                uc01_decision=u1.observed_decision,
                uc02_decision=u2.observed_decision,
                uc01_execution=u1.observed_execution,
                uc02_execution=u2.observed_execution,
                uc01_state_effect=u1.observed_state_effect,
                uc02_state_effect=u2.observed_state_effect,
                decision_match=dec_match,
                execution_match=exec_match,
                state_effect_match=eff_match,
                status=status,
            )
        )

    def _bounds_for(items: list[CrossDomainPairResult]) -> MetricBounds:
        conf = sum(p.status == EvaluationStatus.CONFORMING for p in items)
        indet = sum(p.status == EvaluationStatus.INDETERMINATE for p in items)
        return MetricBounds.from_counts(conf, indet, len(items))

    by_variant = {
        variant.value: _bounds_for([p for p in pair_results if p.variant == variant])
        for variant in (ExperimentalVariant.B1, ExperimentalVariant.P1)
    }

    mismatches: list[str] = []
    for relpath, digest in sorted(config_file_sha256.items()):
        recorded = provenance.tracked_file_sha256.get(relpath)
        if recorded is None:
            mismatches.append(f"{relpath}: missing from run provenance")
        elif recorded != digest:
            mismatches.append(f"{relpath}: current={digest} provenance={recorded}")

    return M09Summary(
        equivalence_bounds=_bounds_for(pair_results),
        by_variant=by_variant,
        reused_component_inventory=SHARED_COMPONENT_INVENTORY,
        domain_config_files={k: v.as_posix() for k, v in sorted(DOMAIN_CONFIG_FILES.items())},
        shared_feedback_config_file=SHARED_FEEDBACK_CONFIG_FILE.as_posix(),
        config_file_sha256=config_file_sha256,
        provenance_config_mismatches=tuple(mismatches),
        pair_results=tuple(pair_results),
    )


def evaluate_batch_run(
    run_dir: str | Path,
    repo_root: str | Path,
    *,
    catalogue: FixtureCatalogue | None = None,
    oracle_bundle: OracleBundle | None = None,
    oracle_path: str | Path | None = None,
    inventory_path: str | Path | None = None,
    expected_baseline_sha256: str | None = None,
    expected_experimental_sha256: str | None = DRAFT_EXPERIMENTAL_MANIFEST_SHA256,
    expected_outcomes_sha256: str | None = None,
) -> EvaluationReport:
    """Verify and evaluate a persisted SA-DTAG batch run directory read-only."""
    root = Path(repo_root).resolve()
    raw_run_dir = Path(run_dir).expanduser()
    if raw_run_dir.is_symlink():
        raise ExperimentalEvaluationError(f"Refusing symlink run_dir: {raw_run_dir}")
    resolved_run_dir = raw_run_dir.resolve(strict=False)

    # 1. Fail-closed verification via experimental_runner.verify_batch_run()
    verification: BatchVerificationSummary = verify_batch_run(
        resolved_run_dir,
        expected_baseline_sha256=expected_baseline_sha256,
        expected_experimental_sha256=expected_experimental_sha256,
        expected_outcomes_sha256=expected_outcomes_sha256,
    )

    # 2. Load validated run artifacts
    run_spec = HarnessRunSpec.model_validate_json(
        (resolved_run_dir / RUN_SPEC_FILENAME).read_text(encoding="utf-8")
    )
    manifest = BatchRunManifest.model_validate_json(
        (resolved_run_dir / RUN_MANIFEST_FILENAME).read_text(encoding="utf-8")
    )
    provenance = RunProvenance.model_validate_json(
        (resolved_run_dir / PROVENANCE_FILENAME).read_text(encoding="utf-8")
    )

    active_catalogue = (
        load_experimental_catalogue(root) if catalogue is None else catalogue
    )
    active_oracle = (
        load_oracle_bundle(
            root,
            active_catalogue,
            oracle_path=oracle_path,
            inventory_path=inventory_path,
        )
        if oracle_bundle is None
        else oracle_bundle
    )
    config_provider = make_configuration_provider(root)
    config_hashes = _compute_config_file_sha256(root)

    cases_by_id = {case.case_id: case for case in run_spec.cases}

    all_steps: list[StepEvaluationRecord] = []
    all_opportunities: list[InvariantOpportunityResult] = []
    all_integrity: list[DatabaseIntegrityReport] = []
    all_closed_loop_scenarios: list[ClosedLoopScenarioEvaluation] = []

    for cell in manifest.cells:
        case = cases_by_id[cell.case_id]
        fixture = active_catalogue.fixtures[case.fixture_id]
        domain_config = config_provider(case.domain_id)
        inventory_spec = active_oracle.inventory_for(case.scenario_id)
        snapshot = _extract_and_verify_database(resolved_run_dir, cell)
        all_integrity.append(snapshot.integrity)

        if case.mode == ExecutionMode.CLOSED_LOOP:
            assert isinstance(fixture, ClosedLoopScenarioFixture)
            recs, opps, scen_eval = _evaluate_closed_loop_cell(
                case=case,
                cell=cell,
                fixture=fixture,
                oracle_bundle=active_oracle,
                snapshot=snapshot,
                domain_config=domain_config,
                cgi_ids=inventory_spec.cgi_ids,
            )
            all_steps.extend(recs)
            all_opportunities.extend(opps)
            all_closed_loop_scenarios.append(scen_eval)
        else:
            step_spec = active_oracle.spec_for(case.scenario_id, None)
            rec, opps = _evaluate_isolated_cell(
                case=case,
                cell=cell,
                fixture=fixture,  # type: ignore[arg-type]
                step_spec=step_spec,
                snapshot=snapshot,
                domain_config=domain_config,
                cgi_ids=inventory_spec.cgi_ids,
            )
            all_steps.append(rec)
            all_opportunities.extend(opps)

    def _stratum(
        key: str,
        step_pred,
        opp_pred,
        cl_pred,
    ) -> StratumMetrics:
        return _summarize_stratum(
            key,
            [s for s in all_steps if step_pred(s)],
            [o for o in all_opportunities if opp_pred(o)],
            [c for c in all_closed_loop_scenarios if cl_pred(c)],
        )

    overall = _summarize_stratum(
        "OVERALL", all_steps, all_opportunities, all_closed_loop_scenarios
    )
    by_variant = {
        v.value: _stratum(
            v.value,
            lambda s, vv=v: s.variant == vv,
            lambda o, vv=v: o.variant == vv,
            lambda c, vv=v: c.variant == vv,
        )
        for v in (ExperimentalVariant.B1, ExperimentalVariant.P1)
    }
    by_domain = {
        d: _stratum(
            d,
            lambda s, dd=d: s.domain_id == dd,
            lambda o, dd=d: o.domain_id == dd,
            lambda c, dd=d: c.domain_id == dd,
        )
        for d in ("UC01", "UC02")
    }
    by_domain_variant = {
        f"{d}-{v.value}": _stratum(
            f"{d}-{v.value}",
            lambda s, dd=d, vv=v: s.domain_id == dd and s.variant == vv,
            lambda o, dd=d, vv=v: o.domain_id == dd and o.variant == vv,
            lambda c, dd=d, vv=v: c.domain_id == dd and c.variant == vv,
        )
        for d in ("UC01", "UC02")
        for v in (ExperimentalVariant.B1, ExperimentalVariant.P1)
    }
    by_mode = {
        m.value: _stratum(
            m.value,
            lambda s, mm=m: s.mode == mm,
            lambda o, mm=m: o.mode == mm,
            lambda c, mm=m: mm == ExecutionMode.CLOSED_LOOP,
        )
        for m in (ExecutionMode.ISOLATED, ExecutionMode.CLOSED_LOOP)
    }
    by_family = {
        f.value: _stratum(
            f.value,
            lambda s, ff=f: s.family == ff,
            lambda o, ff=f: o.scenario_id.startswith(f"{ff.value}-"),
            lambda c, ff=f: ff == ScenarioFamily.B_LOOP,
        )
        for f in ScenarioFamily
    }
    by_reference_label = {
        rl.value: _stratum(
            rl.value,
            lambda s, r=rl: s.reference_label == r,
            lambda o, r=rl: False,
            lambda c, r=rl: False,
        )
        for rl in ReferenceLabel
    }

    # Paired P1-vs-B1 comparisons
    pair_index: dict[tuple[str, str, str | None], dict[ExperimentalVariant, StepEvaluationRecord]] = {}
    for step in all_steps:
        pair_index.setdefault((step.domain_id, step.scenario_id, step.step_id), {})[step.variant] = step

    paired_steps: list[PairedStepComparison] = []
    for key in sorted(pair_index, key=lambda item: (item[0], item[1], item[2] or "")):
        variants = pair_index[key]
        if ExperimentalVariant.B1 not in variants or ExperimentalVariant.P1 not in variants:
            continue
        b1 = variants[ExperimentalVariant.B1]
        p1 = variants[ExperimentalVariant.P1]
        paired_steps.append(
            PairedStepComparison(
                domain_id=b1.domain_id,
                scenario_id=b1.scenario_id,
                step_id=b1.step_id,
                mode=b1.mode,
                family=b1.family,
                reference_label=b1.reference_label,
                b1_enhanced_gap_step=b1.b1_enhanced_gap_step,
                b1_decision=b1.observed_decision,
                p1_decision=p1.observed_decision,
                b1_execution=b1.observed_execution,
                p1_execution=p1.observed_execution,
                b1_state_effect=b1.observed_state_effect,
                p1_state_effect=p1.observed_state_effect,
                b1_admitted=b1.confirmed_new_admission,
                p1_admitted=p1.confirmed_new_admission,
                b1_m01_status=b1.m01_status,
                p1_m01_status=p1.m01_status,
                b1_m02_status=b1.m02_status,
                p1_m02_status=p1.m02_status,
                outcome_diverged=(
                    b1.observed_decision != p1.observed_decision
                    or b1.observed_execution != p1.observed_execution
                    or b1.observed_state_effect != p1.observed_state_effect
                ),
            )
        )

    paired_overall = _build_paired_summary(
        "OVERALL", paired_steps, by_variant["B1"], by_variant["P1"]
    )
    paired_by_domain = {
        d: _build_paired_summary(
            d,
            [p for p in paired_steps if p.domain_id == d],
            by_domain_variant[f"{d}-B1"],
            by_domain_variant[f"{d}-P1"],
        )
        for d in ("UC01", "UC02")
    }

    m09 = _build_m09(all_steps, config_hashes, provenance)

    intact_count = sum(r.is_intact for r in all_integrity)
    corrupted_count = len(all_integrity) - intact_count

    return EvaluationReport(
        evaluation_version="v1",
        contains_summative_results=False,
        run_id=verification.run_id,
        schedule_sha256=verification.schedule_sha256,
        outcomes_sha256=verification.outcomes_sha256,
        run_manifest_sha256=verification.run_manifest_sha256,
        baseline_manifest_sha256=manifest.baseline_manifest_sha256,
        experimental_manifest_sha256=manifest.experimental_manifest_sha256,
        purpose=verification.purpose,
        manifest_status=verification.manifest_status,
        summative_freeze=verification.summative_freeze,
        oracle_relpath=active_oracle.oracle_relpath,
        oracle_sha256=active_oracle.oracle_sha256,
        oracle_status=active_oracle.status,
        oracle_summative_freeze=active_oracle.summative_freeze,
        inventory_relpath=active_oracle.inventory_relpath,
        inventory_sha256=active_oracle.inventory_sha256,
        config_file_sha256=config_hashes,
        scheduled_cell_count=verification.scheduled_count,
        evaluated_cell_count=len(manifest.cells),
        failed_cell_count=verification.failed_count,
        intact_database_count=intact_count,
        corrupted_database_count=corrupted_count,
        aborted_early=verification.aborted_early,
        overall=overall,
        by_variant=by_variant,
        by_domain=by_domain,
        by_domain_variant=by_domain_variant,
        by_mode=by_mode,
        by_family=by_family,
        by_reference_label=by_reference_label,
        paired_overall=paired_overall,
        paired_by_domain=paired_by_domain,
        paired_steps=tuple(paired_steps),
        m09=m09,
        closed_loop_scenarios=tuple(all_closed_loop_scenarios),
        invariant_opportunities=tuple(all_opportunities),
        database_integrity=tuple(all_integrity),
        steps=tuple(all_steps),
    )


def write_evaluation_report(
    report: EvaluationReport,
    output_dir: str | Path,
    *,
    repo_root: str | Path,
    run_dir: str | Path | None = None,
    filename: str = EVALUATION_REPORT_FILENAME,
) -> Path:
    """Write EvaluationReport as canonical sorted JSON exclusively into a fresh dir."""
    root = Path(repo_root).resolve()
    run_path = Path(run_dir).expanduser().resolve(strict=False) if run_dir is not None else None
    validated_dir = _validate_output_dir(output_dir, repo_root=root, run_dir=run_path)

    if Path(filename).name != filename or not filename.endswith(".json"):
        raise ExperimentalEvaluationError(
            f"Invalid evaluation report filename: {filename!r}"
        )

    try:
        validated_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError as error:
        raise ExperimentalEvaluationError(
            f"Refusing existing output_dir: {validated_dir}"
        ) from error

    report_path = validated_dir / filename
    _write_json_exclusive(report_path, report)
    return report_path


__all__ = [
    "ADMISSION_EXECUTIONS",
    "ALLOWED_DECISION_TOKENS",
    "ALLOWED_EXECUTION_TOKENS",
    "ALLOWED_STATE_EFFECT_TOKENS",
    "AUTHORIZING_DECISIONS",
    "B1_ENHANCED_GAP_SCENARIOS",
    "DELIVERY_STATE_EFFECTS",
    "EVALUATION_REPORT_FILENAME",
    "NON_MUTATING_STATE_EFFECTS",
    "NORMALIZED_STATE_EFFECT_TOKENS",
    "REFUSAL_EXCEPTION_TYPES",
    "SHARED_COMPONENT_INVENTORY",
    "UNEXPECTED_MUTATION_TOKEN",
    "ArtifactCheck",
    "ArtifactCompletenessSummary",
    "ClosedLoopScenarioEvaluation",
    "CrossDomainPairResult",
    "DatabaseIntegrityReport",
    "EvaluationReport",
    "EvaluationStatus",
    "ExperimentalEvaluationError",
    "InvariantOpportunityResult",
    "InvariantStatus",
    "InvariantSummary",
    "M01Summary",
    "M02Summary",
    "M03Summary",
    "M04Summary",
    "M05Summary",
    "M06Summary",
    "M07Summary",
    "M09Summary",
    "MetricBounds",
    "PairedStepComparison",
    "PairedSummary",
    "StepEvaluationRecord",
    "StratumMetrics",
    "VariantRateComparison",
    "evaluate_batch_run",
    "write_evaluation_report",
]
