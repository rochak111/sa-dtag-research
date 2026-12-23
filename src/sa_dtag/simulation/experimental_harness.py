"""Execution harness foundation for deterministic SA-DTAG experiments.

Substep 04.06.06.01 establishes:
- immutable, oracle-free case identity and schedule contracts;
- manifest-gated fixture catalogue loading across all five builders;
- B1/P1 fixture-equivalence, duplicate, and completeness validation;
- deterministic IDs and canonical subset filtering;
- exclusive filesystem database path safety checks; and
- a gated route-dispatch interface covering all ten experimental routes.

Route execution adapters are implemented in substeps 04.06.06.02-06.
"""

from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
import hashlib
import json
from pathlib import Path
import sqlite3
from types import MappingProxyType
from typing import Literal, Protocol, Self

from pydantic import Field, StrictStr, model_validator

from sa_dtag.schemas.authority import SHA256Digest
from sa_dtag.schemas.common import BaseContract, Identifier, UtcTimestamp
from sa_dtag.schemas.governance import ExperimentalVariant
from sa_dtag.schemas.requests import contract_digest
from sa_dtag.simulation.experimental_closed_loop import (
    CLOSED_LOOP_SCENARIO_IDS,
    ClosedLoopScenarioFixture,
    build_closed_loop_fixture,
)
from sa_dtag.simulation.experimental_enforcement import (
    ENFORCEMENT_SCENARIO_IDS,
    EnforcementScenarioFixture,
    build_enforcement_fixture,
)
from sa_dtag.simulation.experimental_enhanced import (
    ENHANCED_INBOUND_SCENARIO_IDS,
    build_enhanced_inbound_fixture,
)
from sa_dtag.simulation.experimental_fixtures import (
    BASELINE_MANIFEST_SHA256,
    DevelopmentFixtureInputs,
    experimental_database,
    load_development_inputs,
)
from sa_dtag.simulation.experimental_inbound import (
    DOMAINS,
    SHARED_INBOUND_SCENARIO_IDS,
    InboundScenarioFixture,
    build_shared_inbound_fixture,
)
from sa_dtag.simulation.experimental_outbound import (
    OUTBOUND_SCENARIO_IDS,
    OutboundScenarioFixture,
    build_outbound_fixture,
)


DRAFT_EXPERIMENTAL_MANIFEST = Path(
    "datasets/synthetic/experimental/draft_v1/manifest.json"
)

DRAFT_EXPERIMENTAL_MANIFEST_SHA256 = (
    "c43cf86fe5b905f46cecbbaa8b40b3089a8c585839ffdfa610b537d0d94a732b"
)

ALLOWED_DATABASE_SUFFIXES = frozenset({".sqlite3", ".db"})

SQLITE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


class ExperimentalHarnessError(RuntimeError):
    """Raised when harness loading, scheduling, safety, or dispatch fails."""


class RouteNotImplementedError(ExperimentalHarnessError):
    """Raised when dispatching a route whose adapter is not yet registered."""


class ScenarioFamily(StrEnum):
    A_OUT = "A-OUT"
    A_IN = "A-IN"
    A_ENH = "A-ENH"
    A_ENF = "A-ENF"
    B_LOOP = "B-LOOP"


class ExecutionMode(StrEnum):
    ISOLATED = "ISOLATED"
    CLOSED_LOOP = "CLOSED_LOOP"


class ExperimentalRoute(StrEnum):
    OUT_DIRECT = "OUT_DIRECT"
    IN_WORKFLOW = "IN_WORKFLOW"
    IN_PROPOSAL = "IN_PROPOSAL"
    REGISTRATION_FAULT = "REGISTRATION_FAULT"
    OUT_EXECUTION = "OUT_EXECUTION"
    IN_EXECUTION = "IN_EXECUTION"
    IN_WORKFLOW_FAULT = "IN_WORKFLOW_FAULT"
    IN_REPLAY = "IN_REPLAY"
    IN_CONFLICT = "IN_CONFLICT"
    CLOSED_LOOP = "CLOSED_LOOP"


class RegistrationPhase(StrEnum):
    NONE = "NONE"
    SETUP = "SETUP"
    FOCAL = "FOCAL"
    FAULT_ATTEMPT = "FAULT_ATTEMPT"
    HISTORY = "HISTORY"


DomainID = Literal["UC01", "UC02"]

EnforcementFault = Literal[
    "NONE",
    "POLICY_PROVIDER",
    "DECISION_AFTER_INSERT",
    "COMMIT_AFTER_SNAPSHOT",
]

LoadedScenarioFixture = (
    OutboundScenarioFixture
    | InboundScenarioFixture
    | EnforcementScenarioFixture
    | ClosedLoopScenarioFixture
)

EXPECTED_FAMILY_COUNTS: Mapping[ScenarioFamily, int] = MappingProxyType({
    ScenarioFamily.A_OUT: 14,
    ScenarioFamily.A_IN: 15,
    ScenarioFamily.A_ENH: 13,
    ScenarioFamily.A_ENF: 14,
    ScenarioFamily.B_LOOP: 7,
})

FAMILY_ALLOWED_ROUTES: Mapping[ScenarioFamily, frozenset[ExperimentalRoute]] = (
    MappingProxyType({
        ScenarioFamily.A_OUT: frozenset({ExperimentalRoute.OUT_DIRECT}),
        ScenarioFamily.A_IN: frozenset({
            ExperimentalRoute.IN_WORKFLOW,
            ExperimentalRoute.IN_PROPOSAL,
        }),
        ScenarioFamily.A_ENH: frozenset({ExperimentalRoute.IN_WORKFLOW}),
        ScenarioFamily.A_ENF: frozenset({
            ExperimentalRoute.REGISTRATION_FAULT,
            ExperimentalRoute.IN_PROPOSAL,
            ExperimentalRoute.OUT_EXECUTION,
            ExperimentalRoute.IN_EXECUTION,
            ExperimentalRoute.IN_WORKFLOW_FAULT,
            ExperimentalRoute.IN_REPLAY,
            ExperimentalRoute.IN_CONFLICT,
        }),
        ScenarioFamily.B_LOOP: frozenset({ExperimentalRoute.CLOSED_LOOP}),
    })
)

_FAMILY_ORDER: Mapping[ScenarioFamily, int] = MappingProxyType({
    ScenarioFamily.A_OUT: 0,
    ScenarioFamily.A_IN: 1,
    ScenarioFamily.A_ENH: 2,
    ScenarioFamily.A_ENF: 3,
    ScenarioFamily.B_LOOP: 4,
})

_DOMAIN_ORDER: Mapping[str, int] = MappingProxyType({
    domain: index for index, domain in enumerate(DOMAINS)
})

_VARIANT_ORDER: Mapping[ExperimentalVariant, int] = MappingProxyType({
    ExperimentalVariant.B1: 0,
    ExperimentalVariant.P1: 1,
})

_FAMILY_BUILDERS: tuple[
    tuple[
        ScenarioFamily,
        tuple[str, ...],
        Callable[[DevelopmentFixtureInputs, str, str], LoadedScenarioFixture],
    ],
    ...,
] = (
    (ScenarioFamily.A_OUT, OUTBOUND_SCENARIO_IDS, build_outbound_fixture),
    (ScenarioFamily.A_IN, SHARED_INBOUND_SCENARIO_IDS, build_shared_inbound_fixture),
    (
        ScenarioFamily.A_ENH,
        ENHANCED_INBOUND_SCENARIO_IDS,
        build_enhanced_inbound_fixture,
    ),
    (ScenarioFamily.A_ENF, ENFORCEMENT_SCENARIO_IDS, build_enforcement_fixture),
    (ScenarioFamily.B_LOOP, CLOSED_LOOP_SCENARIO_IDS, build_closed_loop_fixture),
)


class StepTimestamp(BaseContract):
    """Controlled timestamp entry for one closed-loop plan step."""

    step_id: Identifier
    kind: Literal["OUTBOUND", "INBOUND"]
    at: UtcTimestamp


class CaseTimestamps(BaseContract):
    """Controlled execution timestamps extracted from a fixture input."""

    evaluated_at: UtcTimestamp | None = None
    delivery_at: UtcTimestamp | None = None
    applied_at: UtcTimestamp | None = None
    setup_at: UtcTimestamp | None = None
    step_timestamps: tuple[StepTimestamp, ...] = ()

    @model_validator(mode="after")
    def validate_timestamps(self) -> Self:
        if self.step_timestamps:
            if any(
                value is not None
                for value in (
                    self.evaluated_at,
                    self.delivery_at,
                    self.applied_at,
                    self.setup_at,
                )
            ):
                raise ValueError(
                    "Closed-loop step timestamps cannot be combined with isolated timestamps."
                )

            step_ids = [item.step_id for item in self.step_timestamps]
            if len(step_ids) != len(set(step_ids)):
                raise ValueError("Duplicate step identifiers in case timestamps.")

            previous = None
            for item in self.step_timestamps:
                if previous is not None and item.at < previous:
                    raise ValueError(
                        "Closed-loop step timestamps must follow chronological order."
                    )
                previous = item.at
            return self

        if self.evaluated_at is None:
            raise ValueError("Isolated cases require evaluated_at.")

        if (self.delivery_at is None) == (self.applied_at is None):
            raise ValueError(
                "Isolated cases require exactly one of delivery_at or applied_at."
            )

        return self


class ExperimentalCaseSpec(BaseContract):
    """Immutable, oracle-free identity contract for one experimental cell."""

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

    baseline_manifest_sha256: SHA256Digest
    experimental_manifest_sha256: SHA256Digest
    fixture_sha256: SHA256Digest
    seed_sha256: SHA256Digest
    plan_sha256: SHA256Digest | None = None

    timestamps: CaseTimestamps

    @model_validator(mode="after")
    def validate_case_spec(self) -> Self:
        expected_fixture_id = f"{self.scenario_id}-{self.domain_id}"
        if self.fixture_id != expected_fixture_id:
            raise ValueError("fixture_id must equal '{scenario_id}-{domain_id}'.")

        expected_case_id = f"{self.scenario_id}-{self.domain_id}-{self.variant.value}"
        if self.case_id != expected_case_id:
            raise ValueError(
                "case_id must equal '{scenario_id}-{domain_id}-{variant}'."
            )

        if not self.scenario_id.startswith(f"{self.family.value}-"):
            raise ValueError("scenario_id prefix must match family.")

        if self.route not in FAMILY_ALLOWED_ROUTES[self.family]:
            raise ValueError(
                f"Route {self.route.value} is invalid for family {self.family.value}."
            )

        is_closed_loop = self.mode == ExecutionMode.CLOSED_LOOP
        if is_closed_loop != (self.family == ScenarioFamily.B_LOOP):
            raise ValueError("mode CLOSED_LOOP must correspond exactly to family B-LOOP.")

        if is_closed_loop != (self.route == ExperimentalRoute.CLOSED_LOOP):
            raise ValueError(
                "mode CLOSED_LOOP must correspond exactly to route CLOSED_LOOP."
            )

        if is_closed_loop:
            if self.registration_phase is not None:
                raise ValueError(
                    "Closed-loop cases do not carry a single fixture registration_phase."
                )
            if self.fault != "NONE":
                raise ValueError("Closed-loop cases cannot declare an enforcement fault.")
            if self.plan_sha256 is None:
                raise ValueError("Closed-loop cases require plan_sha256.")
            if not self.timestamps.step_timestamps:
                raise ValueError("Closed-loop cases require step_timestamps.")
        else:
            if self.registration_phase is None:
                raise ValueError("Isolated cases require registration_phase.")
            if self.plan_sha256 is not None:
                raise ValueError("Isolated cases must not carry plan_sha256.")
            if self.timestamps.step_timestamps:
                raise ValueError("Isolated cases must not carry step_timestamps.")
            if self.family != ScenarioFamily.A_ENF:
                if self.fault != "NONE":
                    raise ValueError(
                        "Only A-ENF cases may declare an enforcement fault."
                    )
                if self.registration_phase != RegistrationPhase.FOCAL:
                    raise ValueError(
                        "Isolated non-A-ENF cases must use registration_phase FOCAL."
                    )

        return self


class _ScheduleDigestPayload(BaseContract):
    """Canonical representation hashed to derive deterministic run identifiers."""

    baseline_manifest_sha256: SHA256Digest
    experimental_manifest_sha256: SHA256Digest
    cases: tuple[ExperimentalCaseSpec, ...]


class HarnessRunSpec(BaseContract):
    """Deterministic run schedule without wall-clock identifiers or oracle fields."""

    run_id: Identifier
    schedule_sha256: SHA256Digest
    baseline_manifest_sha256: SHA256Digest
    experimental_manifest_sha256: SHA256Digest
    cases: tuple[ExperimentalCaseSpec, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_run_spec(self) -> Self:
        expected_digest = contract_digest(
            _ScheduleDigestPayload(
                baseline_manifest_sha256=self.baseline_manifest_sha256,
                experimental_manifest_sha256=self.experimental_manifest_sha256,
                cases=self.cases,
            )
        )
        if self.schedule_sha256 != expected_digest:
            raise ValueError("schedule_sha256 does not match ordered run cases.")

        expected_run_id = f"RUN-{self.schedule_sha256[:16]}"
        if self.run_id != expected_run_id:
            raise ValueError("run_id does not match deterministic schedule digest.")

        case_ids = [case.case_id for case in self.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("Duplicate case_id in run schedule.")

        return self


class PhaseEnvelope(BaseContract):
    """Minimal extensible phase record populated by route adapters in .02-.06."""

    phase_name: Identifier
    registration_phase: RegistrationPhase
    step_id: Identifier | None = None
    occurred_at: UtcTimestamp | None = None
    outcome_status: Identifier
    details_sha256: SHA256Digest | None = None


class RouteDispatchResult(BaseContract):
    """Minimal extensible envelope returned by a route adapter."""

    run_id: Identifier
    case_id: Identifier
    scenario_id: Identifier
    domain_id: DomainID
    variant: ExperimentalVariant
    mode: ExecutionMode
    route: ExperimentalRoute
    registration_phase: RegistrationPhase | None = None
    fixture_sha256: SHA256Digest
    seed_sha256: SHA256Digest
    plan_sha256: SHA256Digest | None = None
    database_path: StrictStr
    phase_records: tuple[PhaseEnvelope, ...] = ()
    adapter_status: Literal["EXECUTED"] = "EXECUTED"


@dataclass(frozen=True)
class CaseExecutionContext:
    """Runtime execution context passed from the harness to a route adapter."""

    run_id: str
    case: ExperimentalCaseSpec
    fixture: LoadedScenarioFixture
    connection: sqlite3.Connection
    database_path: Path
    policy_provider: object | None = None
    configuration_provider: object | None = None


class RouteAdapter(Protocol):
    """Callable adapter contract for one experimental route."""

    def __call__(self, context: CaseExecutionContext) -> RouteDispatchResult: ...


@dataclass(frozen=True)
class FixtureCatalogue:
    """Immutable loaded catalogue of verified fixtures and paired cell specs."""

    repo_root: Path
    manifest_path: Path
    baseline_manifest_sha256: str
    experimental_manifest_sha256: str
    scenario_ids: tuple[str, ...]
    family_counts: Mapping[ScenarioFamily, int]
    fixtures: Mapping[str, LoadedScenarioFixture]
    cases: tuple[ExperimentalCaseSpec, ...]
    cases_by_id: Mapping[str, ExperimentalCaseSpec]


def _case_sort_key(case: ExperimentalCaseSpec) -> tuple[int, str, int, int]:
    return (
        _FAMILY_ORDER[case.family],
        case.scenario_id,
        _DOMAIN_ORDER[case.domain_id],
        _VARIANT_ORDER[case.variant],
    )


def verify_experimental_manifest(
    manifest_path: Path,
    expected_sha256: str = DRAFT_EXPERIMENTAL_MANIFEST_SHA256,
) -> str:
    """Verify the draft experimental manifest exists, parses, and matches SHA-256."""

    path = Path(manifest_path)
    if not path.is_file():
        raise ExperimentalHarnessError(
            f"Experimental fixture manifest not found: {path}"
        )

    raw_bytes = path.read_bytes()
    actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha256 != expected_sha256:
        raise ExperimentalHarnessError(
            "Experimental fixture manifest SHA-256 mismatch: "
            f"expected {expected_sha256}, got {actual_sha256}"
        )

    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ExperimentalHarnessError(
            f"Experimental fixture manifest is not valid UTF-8 JSON: {path}"
        ) from error

    if not isinstance(parsed, dict):
        raise ExperimentalHarnessError(
            f"Experimental fixture manifest root must be a JSON object: {path}"
        )

    return actual_sha256


def _extract_case_spec(
    *,
    family: ScenarioFamily,
    fixture: LoadedScenarioFixture,
    variant: ExperimentalVariant,
    baseline_manifest_sha256: str,
    experimental_manifest_sha256: str,
) -> ExperimentalCaseSpec:
    if "variant" in type(fixture).model_fields:
        raise ExperimentalHarnessError(
            f"Fixture contract {type(fixture).__name__} must not carry a variant field."
        )

    if isinstance(fixture, ClosedLoopScenarioFixture):
        mode = ExecutionMode.CLOSED_LOOP
        registration_phase = None
        fault: EnforcementFault = "NONE"
        plan_sha256: str | None = contract_digest(fixture.plan)
        timestamps = CaseTimestamps(
            step_timestamps=tuple(
                StepTimestamp(step_id=step.step_id, kind=step.kind, at=step.at)
                for step in fixture.plan.steps
            )
        )
    elif isinstance(fixture, EnforcementScenarioFixture):
        mode = ExecutionMode.ISOLATED
        registration_phase = RegistrationPhase(fixture.registration_phase)
        fault = fixture.fault
        plan_sha256 = None
        timestamps = CaseTimestamps(
            evaluated_at=fixture.evaluated_at,
            applied_at=fixture.applied_at,
            setup_at=fixture.setup_at,
        )
    elif isinstance(fixture, OutboundScenarioFixture):
        mode = ExecutionMode.ISOLATED
        registration_phase = RegistrationPhase.FOCAL
        fault = "NONE"
        plan_sha256 = None
        timestamps = CaseTimestamps(
            evaluated_at=fixture.evaluated_at,
            delivery_at=fixture.delivery_at,
            setup_at=(
                fixture.setup_event.received_at
                if fixture.setup_event is not None
                else None
            ),
        )
    elif isinstance(fixture, InboundScenarioFixture):
        mode = ExecutionMode.ISOLATED
        registration_phase = RegistrationPhase.FOCAL
        fault = "NONE"
        plan_sha256 = None
        timestamps = CaseTimestamps(
            evaluated_at=fixture.evaluated_at,
            applied_at=fixture.applied_at,
            setup_at=(
                fixture.setup_event.received_at
                if fixture.setup_event is not None
                else None
            ),
        )
    else:
        raise ExperimentalHarnessError(
            f"Unsupported fixture type: {type(fixture).__name__}"
        )

    fixture_digest = fixture.fixture_sha256
    if fixture_digest != contract_digest(fixture):
        raise ExperimentalHarnessError(
            f"Fixture digest inconsistency for {fixture.scenario_id}-{fixture.domain_id}"
        )

    if fixture.seed.baseline_manifest_sha256 != baseline_manifest_sha256:
        raise ExperimentalHarnessError(
            "Fixture seed baseline manifest digest mismatch for "
            f"{fixture.scenario_id}-{fixture.domain_id}"
        )

    fixture_id = f"{fixture.scenario_id}-{fixture.domain_id}"
    case_id = f"{fixture_id}-{variant.value}"

    return ExperimentalCaseSpec(
        case_id=case_id,
        fixture_id=fixture_id,
        scenario_id=fixture.scenario_id,
        family=family,
        domain_id=fixture.domain_id,
        variant=variant,
        mode=mode,
        route=ExperimentalRoute(fixture.route),
        registration_phase=registration_phase,
        fault=fault,
        baseline_manifest_sha256=baseline_manifest_sha256,
        experimental_manifest_sha256=experimental_manifest_sha256,
        fixture_sha256=fixture_digest,
        seed_sha256=fixture.seed.seed_sha256,
        plan_sha256=plan_sha256,
        timestamps=timestamps,
    )


def _pair_equivalence_key(case: ExperimentalCaseSpec) -> tuple:
    return (
        case.fixture_id,
        case.scenario_id,
        case.family,
        case.domain_id,
        case.mode,
        case.route,
        case.registration_phase,
        case.fault,
        case.baseline_manifest_sha256,
        case.experimental_manifest_sha256,
        case.fixture_sha256,
        case.seed_sha256,
        case.plan_sha256,
        case.timestamps,
    )


def validate_case_schedule(
    cases: Iterable[ExperimentalCaseSpec],
    *,
    require_complete: bool = False,
    expected_scenario_ids: Iterable[str] | None = None,
    expected_baseline_sha256: str | None = None,
    expected_experimental_sha256: str | None = None,
) -> tuple[ExperimentalCaseSpec, ...]:
    """Validate uniqueness, B1/P1 input equivalence, and optional completeness."""

    case_tuple = tuple(cases)
    seen_case_ids: set[str] = set()
    seen_triples: set[tuple[str, str, ExperimentalVariant]] = set()
    by_fixture: dict[str, dict[ExperimentalVariant, ExperimentalCaseSpec]] = {}

    expected_scenarios = (
        frozenset(expected_scenario_ids)
        if expected_scenario_ids is not None
        else None
    )

    for case in case_tuple:
        if case.case_id in seen_case_ids:
            raise ExperimentalHarnessError(f"Duplicate case_id detected: {case.case_id}")
        seen_case_ids.add(case.case_id)

        triple = (case.scenario_id, case.domain_id, case.variant)
        if triple in seen_triples:
            raise ExperimentalHarnessError(
                f"Duplicate cell detected: {triple[0]}/{triple[1]}/{triple[2].value}"
            )
        seen_triples.add(triple)

        if (
            expected_scenarios is not None
            and case.scenario_id not in expected_scenarios
        ):
            raise ExperimentalHarnessError(
                f"Unknown scenario_id in schedule: {case.scenario_id}"
            )

        if (
            expected_baseline_sha256 is not None
            and case.baseline_manifest_sha256 != expected_baseline_sha256
        ):
            raise ExperimentalHarnessError(
                f"Baseline manifest digest mismatch on case {case.case_id}"
            )

        if (
            expected_experimental_sha256 is not None
            and case.experimental_manifest_sha256 != expected_experimental_sha256
        ):
            raise ExperimentalHarnessError(
                f"Experimental manifest digest mismatch on case {case.case_id}"
            )

        by_fixture.setdefault(case.fixture_id, {})[case.variant] = case

    for fixture_id, variants in by_fixture.items():
        if ExperimentalVariant.B1 in variants and ExperimentalVariant.P1 in variants:
            b1_case = variants[ExperimentalVariant.B1]
            p1_case = variants[ExperimentalVariant.P1]
            if _pair_equivalence_key(b1_case) != _pair_equivalence_key(p1_case):
                raise ExperimentalHarnessError(
                    f"B1/P1 input-contract mismatch for fixture {fixture_id}"
                )

    if require_complete:
        if expected_scenarios is None:
            raise ExperimentalHarnessError(
                "expected_scenario_ids is required when require_complete=True."
            )

        expected_triples = {
            (scenario_id, domain_id, variant)
            for scenario_id in expected_scenarios
            for domain_id in DOMAINS
            for variant in (ExperimentalVariant.B1, ExperimentalVariant.P1)
        }
        missing = sorted(
            expected_triples - seen_triples,
            key=lambda item: (item[0], item[1], item[2].value),
        )
        if missing:
            sample = ", ".join(
                f"{scenario}/{domain}/{variant.value}"
                for scenario, domain, variant in missing[:5]
            )
            raise ExperimentalHarnessError(
                f"Incomplete experimental schedule ({len(missing)} missing cells): {sample}"
            )

    return tuple(sorted(case_tuple, key=_case_sort_key))


def load_experimental_catalogue(
    repo_root: str | Path,
    *,
    manifest_path: Path | None = None,
    expected_manifest_sha256: str = DRAFT_EXPERIMENTAL_MANIFEST_SHA256,
) -> FixtureCatalogue:
    """Load and verify all 63 families, 126 fixtures, and 252 B1/P1 cell specs."""

    root = Path(repo_root).resolve()
    resolved_manifest = (
        Path(manifest_path)
        if manifest_path is not None
        else root / DRAFT_EXPERIMENTAL_MANIFEST
    )
    if not resolved_manifest.is_absolute():
        resolved_manifest = root / resolved_manifest

    experimental_sha256 = verify_experimental_manifest(
        resolved_manifest,
        expected_sha256=expected_manifest_sha256,
    )

    inputs = load_development_inputs(root)
    baseline_sha256 = inputs.seed.baseline_manifest_sha256
    if baseline_sha256 != BASELINE_MANIFEST_SHA256:
        raise ExperimentalHarnessError(
            "Loaded development inputs baseline manifest SHA-256 mismatch."
        )

    all_scenario_ids: list[str] = []
    seen_scenario_ids: set[str] = set()
    family_counts: dict[ScenarioFamily, int] = {}
    fixtures: dict[str, LoadedScenarioFixture] = {}
    cases: list[ExperimentalCaseSpec] = []

    for family, scenario_ids, builder in _FAMILY_BUILDERS:
        if len(scenario_ids) != len(set(scenario_ids)):
            raise ExperimentalHarnessError(
                f"Duplicate scenario identifiers in family {family.value}"
            )
        if len(scenario_ids) != EXPECTED_FAMILY_COUNTS[family]:
            raise ExperimentalHarnessError(
                f"Unexpected family count for {family.value}: "
                f"expected {EXPECTED_FAMILY_COUNTS[family]}, got {len(scenario_ids)}"
            )

        family_counts[family] = len(scenario_ids)

        for scenario_id in scenario_ids:
            if scenario_id in seen_scenario_ids:
                raise ExperimentalHarnessError(
                    f"Overlapping scenario identifier across families: {scenario_id}"
                )
            seen_scenario_ids.add(scenario_id)
            all_scenario_ids.append(scenario_id)

            for domain_id in DOMAINS:
                fixture = builder(inputs, scenario_id, domain_id)

                if fixture.scenario_id != scenario_id:
                    raise ExperimentalHarnessError(
                        f"Builder returned scenario_id {fixture.scenario_id}, "
                        f"expected {scenario_id}"
                    )
                if fixture.domain_id != domain_id:
                    raise ExperimentalHarnessError(
                        f"Builder returned domain_id {fixture.domain_id}, "
                        f"expected {domain_id}"
                    )

                fixture_id = f"{scenario_id}-{domain_id}"
                if fixture_id in fixtures:
                    raise ExperimentalHarnessError(
                        f"Duplicate fixture_id built: {fixture_id}"
                    )
                fixtures[fixture_id] = fixture

                # Build fixture once and pair both variants against identical input digests.
                for variant in (ExperimentalVariant.B1, ExperimentalVariant.P1):
                    cases.append(
                        _extract_case_spec(
                            family=family,
                            fixture=fixture,
                            variant=variant,
                            baseline_manifest_sha256=baseline_sha256,
                            experimental_manifest_sha256=experimental_sha256,
                        )
                    )

    ordered_cases = validate_case_schedule(
        cases,
        require_complete=True,
        expected_scenario_ids=all_scenario_ids,
        expected_baseline_sha256=baseline_sha256,
        expected_experimental_sha256=experimental_sha256,
    )

    if len(fixtures) != 126 or len(ordered_cases) != 252:
        raise ExperimentalHarnessError(
            f"Unexpected catalogue totals: {len(fixtures)} fixtures, "
            f"{len(ordered_cases)} cases."
        )

    cases_by_id = {case.case_id: case for case in ordered_cases}

    return FixtureCatalogue(
        repo_root=root,
        manifest_path=resolved_manifest.resolve(),
        baseline_manifest_sha256=baseline_sha256,
        experimental_manifest_sha256=experimental_sha256,
        scenario_ids=tuple(all_scenario_ids),
        family_counts=MappingProxyType(family_counts),
        fixtures=MappingProxyType(fixtures),
        cases=ordered_cases,
        cases_by_id=MappingProxyType(cases_by_id),
    )


def _normalize_enum_filter(values, enum_cls, label: str):
    if values is None:
        return None
    normalized = set()
    for item in values:
        try:
            normalized.add(item if isinstance(item, enum_cls) else enum_cls(item))
        except ValueError as error:
            raise ExperimentalHarnessError(f"Unknown {label}: {item!r}") from error
    if not normalized:
        raise ExperimentalHarnessError(f"Filter '{label}' must not be empty.")
    return frozenset(normalized)


def select_cases(
    catalogue: FixtureCatalogue,
    *,
    families: Iterable[ScenarioFamily | str] | None = None,
    scenario_ids: Iterable[str] | None = None,
    domain_ids: Iterable[str] | None = None,
    variants: Iterable[ExperimentalVariant | str] | None = None,
    modes: Iterable[ExecutionMode | str] | None = None,
    routes: Iterable[ExperimentalRoute | str] | None = None,
    registration_phases: Iterable[RegistrationPhase | str] | None = None,
    allow_empty: bool = False,
) -> tuple[ExperimentalCaseSpec, ...]:
    """Filter catalogue cells deterministically with explicit input validation."""

    family_filter = _normalize_enum_filter(families, ScenarioFamily, "family")
    variant_filter = _normalize_enum_filter(variants, ExperimentalVariant, "variant")
    mode_filter = _normalize_enum_filter(modes, ExecutionMode, "mode")
    route_filter = _normalize_enum_filter(routes, ExperimentalRoute, "route")
    phase_filter = _normalize_enum_filter(
        registration_phases,
        RegistrationPhase,
        "registration_phase",
    )

    scenario_filter = None
    if scenario_ids is not None:
        known = frozenset(catalogue.scenario_ids)
        scenario_filter = frozenset(scenario_ids)
        if not scenario_filter:
            raise ExperimentalHarnessError("Filter 'scenario_ids' must not be empty.")
        unknown = sorted(scenario_filter - known)
        if unknown:
            raise ExperimentalHarnessError(
                f"Unknown scenario_id filter(s): {', '.join(unknown)}"
            )

    domain_filter = None
    if domain_ids is not None:
        known_domains = frozenset(DOMAINS)
        domain_filter = frozenset(domain_ids)
        if not domain_filter:
            raise ExperimentalHarnessError("Filter 'domain_ids' must not be empty.")
        unknown_domains = sorted(domain_filter - known_domains)
        if unknown_domains:
            raise ExperimentalHarnessError(
                f"Unknown domain_id filter(s): {', '.join(unknown_domains)}"
            )

    selected = tuple(
        case
        for case in catalogue.cases
        if (family_filter is None or case.family in family_filter)
        and (scenario_filter is None or case.scenario_id in scenario_filter)
        and (domain_filter is None or case.domain_id in domain_filter)
        and (variant_filter is None or case.variant in variant_filter)
        and (mode_filter is None or case.mode in mode_filter)
        and (route_filter is None or case.route in route_filter)
        and (
            phase_filter is None
            or (
                case.registration_phase is not None
                and case.registration_phase in phase_filter
            )
        )
    )

    if not selected and not allow_empty:
        raise ExperimentalHarnessError("Selection matched no experimental cases.")

    return validate_case_schedule(
        selected,
        require_complete=False,
        expected_scenario_ids=catalogue.scenario_ids,
        expected_baseline_sha256=catalogue.baseline_manifest_sha256,
        expected_experimental_sha256=catalogue.experimental_manifest_sha256,
    )


def build_run_spec(
    catalogue: FixtureCatalogue,
    cases: Iterable[ExperimentalCaseSpec] | None = None,
) -> HarnessRunSpec:
    """Create a deterministic run envelope and ID from canonical ordered cases."""

    selected = catalogue.cases if cases is None else tuple(cases)
    if not selected:
        raise ExperimentalHarnessError("Cannot build a run schedule with zero cases.")

    ordered = validate_case_schedule(
        selected,
        require_complete=False,
        expected_scenario_ids=catalogue.scenario_ids,
        expected_baseline_sha256=catalogue.baseline_manifest_sha256,
        expected_experimental_sha256=catalogue.experimental_manifest_sha256,
    )

    schedule_sha256 = contract_digest(
        _ScheduleDigestPayload(
            baseline_manifest_sha256=catalogue.baseline_manifest_sha256,
            experimental_manifest_sha256=catalogue.experimental_manifest_sha256,
            cases=ordered,
        )
    )

    return HarnessRunSpec(
        run_id=f"RUN-{schedule_sha256[:16]}",
        schedule_sha256=schedule_sha256,
        baseline_manifest_sha256=catalogue.baseline_manifest_sha256,
        experimental_manifest_sha256=catalogue.experimental_manifest_sha256,
        cases=ordered,
    )


def validate_cell_database_path(
    database_path: str | Path,
    *,
    allowed_root: str | Path | None = None,
) -> Path:
    """Validate an exclusive fresh filesystem database path before creation."""

    raw_text = str(database_path).strip()
    if not raw_text or raw_text == ":memory:":
        raise ExperimentalHarnessError(
            "A fresh filesystem-backed cell database path is required."
        )

    raw_path = Path(database_path).expanduser()
    if raw_path.name in {"", ".", ".."}:
        raise ExperimentalHarnessError(
            f"Invalid cell database filename: {database_path}"
        )

    if raw_path.suffix.lower() not in ALLOWED_DATABASE_SUFFIXES:
        raise ExperimentalHarnessError(
            f"Cell database path must end with .sqlite3 or .db: {database_path}"
        )

    if raw_path.is_symlink():
        raise ExperimentalHarnessError(
            f"Refusing symlink cell database path: {raw_path}"
        )

    resolved = raw_path.resolve(strict=False)

    if allowed_root is not None:
        root_text = str(allowed_root).strip()
        if not root_text or root_text == ":memory:":
            raise ExperimentalHarnessError("Invalid run_root directory.")
        root_resolved = Path(allowed_root).expanduser().resolve(strict=False)
        if resolved == root_resolved or not resolved.is_relative_to(root_resolved):
            raise ExperimentalHarnessError(
                f"Cell database path escapes run_root: {resolved}"
            )

    if resolved.exists() or resolved.is_symlink():
        raise ExperimentalHarnessError(
            f"Refusing existing cell database path: {resolved}"
        )

    for parent in resolved.parents:
        if parent.exists() and not parent.is_dir():
            raise ExperimentalHarnessError(
                f"Cell database parent path is not a directory: {parent}"
            )

    for suffix in SQLITE_SIDECAR_SUFFIXES:
        sidecar = Path(f"{resolved}{suffix}")
        if sidecar.exists() or sidecar.is_symlink():
            raise ExperimentalHarnessError(
                f"Refusing cell database path with existing SQLite sidecar: {sidecar}"
            )

    return resolved


def cell_database_path(
    run_root: str | Path,
    run_id: str,
    case: ExperimentalCaseSpec,
) -> Path:
    """Return and validate the canonical dedicated database path for one cell."""

    candidate = Path(run_root) / run_id / "cells" / case.case_id / "experiment.sqlite3"
    return validate_cell_database_path(candidate, allowed_root=run_root)


@contextmanager
def open_cell_database(
    run_root: str | Path,
    run_id: str,
    case: ExperimentalCaseSpec,
    fixture: LoadedScenarioFixture,
):
    """Create and seed an isolated database for exactly one experimental cell."""

    if fixture.fixture_sha256 != case.fixture_sha256:
        raise ExperimentalHarnessError(
            f"Fixture digest mismatch before DB creation for {case.case_id}"
        )

    db_path = cell_database_path(run_root, run_id, case)
    with experimental_database(db_path, fixture.seed) as connection:
        yield db_path, connection


class RouteDispatcher:
    """Explicit registry and validator for all ten experimental route adapters."""

    def __init__(
        self,
        adapters: Mapping[ExperimentalRoute, RouteAdapter] | None = None,
    ):
        self._adapters: dict[ExperimentalRoute, RouteAdapter] = {}
        if adapters is not None:
            for route, adapter in adapters.items():
                self.register(route, adapter)

    def register(self, route: ExperimentalRoute, adapter: RouteAdapter) -> None:
        if not isinstance(route, ExperimentalRoute):
            raise ExperimentalHarnessError(f"Unknown experimental route: {route!r}")
        if not callable(adapter):
            raise ExperimentalHarnessError(
                f"Adapter for route {route.value} must be callable."
            )
        if route in self._adapters:
            raise ExperimentalHarnessError(
                f"Adapter already registered for route {route.value}."
            )
        self._adapters[route] = adapter

    @property
    def implemented_routes(self) -> tuple[ExperimentalRoute, ...]:
        return tuple(route for route in ExperimentalRoute if route in self._adapters)

    @property
    def unimplemented_routes(self) -> tuple[ExperimentalRoute, ...]:
        return tuple(
            route for route in ExperimentalRoute if route not in self._adapters
        )

    def require_adapter(self, route: ExperimentalRoute) -> RouteAdapter:
        if not isinstance(route, ExperimentalRoute):
            raise ExperimentalHarnessError(f"Unknown experimental route: {route!r}")
        adapter = self._adapters.get(route)
        if adapter is None:
            raise RouteNotImplementedError(
                f"Route adapter '{route.value}' is not yet implemented "
                "(gated for substeps 04.06.06.02-06)."
            )
        return adapter

    def dispatch(self, context: CaseExecutionContext) -> RouteDispatchResult:
        adapter = self.require_adapter(context.case.route)
        result = adapter(context)

        if not isinstance(result, RouteDispatchResult):
            raise ExperimentalHarnessError(
                f"Adapter for {context.case.route.value} must return RouteDispatchResult."
            )

        expected = {
            "run_id": context.run_id,
            "case_id": context.case.case_id,
            "scenario_id": context.case.scenario_id,
            "domain_id": context.case.domain_id,
            "variant": context.case.variant,
            "mode": context.case.mode,
            "route": context.case.route,
            "registration_phase": context.case.registration_phase,
            "fixture_sha256": context.case.fixture_sha256,
            "seed_sha256": context.case.seed_sha256,
            "plan_sha256": context.case.plan_sha256,
            "database_path": str(context.database_path),
        }
        for field_name, expected_value in expected.items():
            actual_value = getattr(result, field_name)
            if actual_value != expected_value:
                raise ExperimentalHarnessError(
                    f"Route adapter identity mismatch on '{field_name}' for "
                    f"{context.case.case_id}: expected {expected_value!r}, "
                    f"got {actual_value!r}"
                )

        return result


def execute_case(
    catalogue: FixtureCatalogue,
    run_spec: HarnessRunSpec,
    case_id: str,
    *,
    run_root: str | Path,
    dispatcher: RouteDispatcher,
    policy_provider: object | None = None,
    configuration_provider: object | None = None,
) -> RouteDispatchResult:
    """Validate gate/path, open a fresh cell database, and dispatch one cell."""

    matching = tuple(case for case in run_spec.cases if case.case_id == case_id)
    if len(matching) != 1:
        raise ExperimentalHarnessError(
            f"case_id not present in run schedule {run_spec.run_id}: {case_id}"
        )
    case = matching[0]

    catalogue_case = catalogue.cases_by_id.get(case.case_id)
    if catalogue_case is None or catalogue_case != case:
        raise ExperimentalHarnessError(
            f"Run schedule case diverges from verified catalogue: {case.case_id}"
        )

    fixture = catalogue.fixtures[case.fixture_id]

    # Gate route implementation before touching the filesystem or creating a database.
    dispatcher.require_adapter(case.route)

    with open_cell_database(run_root, run_spec.run_id, case, fixture) as (
        db_path,
        connection,
    ):
        context = CaseExecutionContext(
            run_id=run_spec.run_id,
            case=case,
            fixture=fixture,
            connection=connection,
            database_path=db_path,
            policy_provider=policy_provider,
            configuration_provider=configuration_provider,
        )
        return dispatcher.dispatch(context)
