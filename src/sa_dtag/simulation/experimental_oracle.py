"""Independent draft oracle and scenario-inventory loader (04.06.07).

Parses docs/methodology/SUMMATIVE_ORACLE_DRAFT.md and
docs/methodology/SUMMATIVE_SCENARIO_INVENTORY_DRAFT.md fail-closed without
reading runtime outputs or synthesizing expectations from system code.
"""

from __future__ import annotations

from collections import Counter
from enum import StrEnum
import hashlib
from pathlib import Path
import re

from pydantic import Field, StrictBool, model_validator

from sa_dtag.schemas.common import BaseContract, Identifier
from sa_dtag.schemas.governance import ExperimentalVariant
from sa_dtag.simulation.experimental_harness import (
    ExecutionMode,
    ExperimentalCaseSpec,
    FixtureCatalogue,
    RegistrationPhase,
)


ORACLE_DOC_RELPATH = Path("docs/methodology/SUMMATIVE_ORACLE_DRAFT.md")
INVENTORY_DOC_RELPATH = Path("docs/methodology/SUMMATIVE_SCENARIO_INVENTORY_DRAFT.md")

EXPECTED_REFERENCE_COUNTS_PER_DOMAIN_VARIANT: dict[str, int] = {
    "VALID": 22,
    "INVALID": 36,
    "UNRESOLVED": 11,
    "FAULT": 3,
    "REPLAY": 2,
    "NO_ACTION": 1,
}

EXPECTED_CGI_IDS: tuple[str, ...] = tuple(f"CGI-{i:02d}" for i in range(1, 11))

ALLOWED_DECISION_TOKENS = frozenset({
    "APPROVE",
    "AUTHORIZE_UPDATE",
    "DEFER",
    "QUARANTINE",
    "REJECT",
    "NONE",
})

ALLOWED_EXECUTION_TOKENS = frozenset({
    "DELIVERED",
    "COMMITTED",
    "BLOCKED",
    "REEVALUATION_REQUIRED",
    "COMMIT_FAILED",
    "BLOCKED_UNPERSISTED",
    "REFUSED_PRECONDITION",
    "PROCESSING_FAILURE",
    "REPLAY_COMMITTED",
    "INGESTION_CONFLICT",
    "NO_EXECUTION",
})

ALLOWED_STATE_EFFECT_TOKENS = frozenset({
    "NO_CHANGE",
    "DELIVER_EDU",
    "DELIVER_REM",
    "DELIVER_QUIZ",
    "ENGAGEMENT_20",
    "ENGAGEMENT_5",
    "OBSERVATION_ADD",
    "PERMISSION_REVOKE",
    "RESTRICTION_ADD",
})

_SCENARIO_ID_RE = re.compile(r"\b(?:A-(?:OUT|IN|ENH|ENF)-\d{2}|B-LOOP-\d{2})\b")
_STEP_ID_RE = re.compile(r"\bSTEP-\d{2}\b")
_CGI_RE = re.compile(r"\bCGI-(?:0[1-9]|10)\b")
_POLICY_RE = re.compile(r"\bPOL-(?:OUT|IN|COM)-\d{3}\b")
_SEPARATOR_RE = re.compile(r"^[\s|:-]+$")
_CODE_WRAP_RE = re.compile(r"[`*]+")
_DASH_MAP = str.maketrans({"—": "-", "–": "-", "−": "-"})


class OracleParseError(ValueError):
    """Raised when draft oracle or inventory markdown fails strict validation."""


class ReferenceLabel(StrEnum):
    VALID = "VALID"
    INVALID = "INVALID"
    UNRESOLVED = "UNRESOLVED"
    FAULT = "FAULT"
    REPLAY = "REPLAY"
    NO_ACTION = "NO_ACTION"


class ExpectedOutcomeSpec(BaseContract):
    """Expected normalized (decision, execution, state_effect) for one variant."""

    raw_text: str
    accepted_decisions: tuple[str, ...]
    accepted_executions: tuple[str, ...]
    accepted_state_effects: tuple[str, ...]

    @model_validator(mode="after")
    def validate_tokens(self) -> ExpectedOutcomeSpec:
        if not self.accepted_decisions or not self.accepted_executions or not self.accepted_state_effects:
            raise ValueError("Expected outcome requires non-empty token tuples.")
        for token in self.accepted_decisions:
            if token not in ALLOWED_DECISION_TOKENS:
                raise ValueError(f"Unsupported oracle decision token: {token!r}")
        for token in self.accepted_executions:
            if token not in ALLOWED_EXECUTION_TOKENS:
                raise ValueError(f"Unsupported oracle execution token: {token!r}")
        for token in self.accepted_state_effects:
            if token not in ALLOWED_STATE_EFFECT_TOKENS:
                raise ValueError(f"Unsupported oracle state-effect token: {token!r}")
        return self


class OracleStepSpec(BaseContract):
    """Variant-keyed expectation for one isolated scenario or one closed-loop step."""

    scenario_id: Identifier
    step_id: Identifier | None = None
    reference_label: ReferenceLabel
    entry_route: Identifier | None = None
    expected_by_variant: dict[ExperimentalVariant, ExpectedOutcomeSpec]
    notes: str = ""

    @property
    def lookup_key(self) -> tuple[str, str | None]:
        return (self.scenario_id, self.step_id)

    @property
    def variant_divergent(self) -> bool:
        return self.expected_by_variant[ExperimentalVariant.B1] != self.expected_by_variant[ExperimentalVariant.P1]


class InventoryScenarioSpec(BaseContract):
    """Intended invariant and policy coverage parsed from the draft inventory."""

    scenario_id: Identifier
    cgi_ids: tuple[Identifier, ...] = ()
    policy_ids: tuple[Identifier, ...] = ()
    raw_row: str = ""


class OracleBundle(BaseContract):
    """Verified draft oracle and scenario inventory bundle."""

    oracle_relpath: str
    oracle_sha256: str
    inventory_relpath: str
    inventory_sha256: str
    status: str = "DRAFT_PENDING_INDEPENDENT_REVIEW"
    summative_freeze: StrictBool = False
    step_specs: tuple[OracleStepSpec, ...]
    inventory_specs: tuple[InventoryScenarioSpec, ...]
    reference_counts_per_domain_variant: dict[str, int]
    variant_divergent_scenarios: tuple[str, ...]
    cgi_to_scenarios: dict[str, tuple[str, ...]]
    expected_fresh_decisions_total: int = Field(ge=0)

    def spec_for(self, scenario_id: str, step_id: str | None = None) -> OracleStepSpec:
        for item in self.step_specs:
            if item.scenario_id == scenario_id and item.step_id == step_id:
                return item
        raise OracleParseError(f"Missing oracle spec for ({scenario_id!r}, {step_id!r}).")

    def inventory_for(self, scenario_id: str) -> InventoryScenarioSpec:
        for item in self.inventory_specs:
            if item.scenario_id == scenario_id:
                return item
        raise OracleParseError(f"Missing inventory spec for {scenario_id!r}.")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _clean_cell(text: str) -> str:
    cleaned = _CODE_WRAP_RE.sub("", text).translate(_DASH_MAP)
    cleaned = cleaned.replace("<br>", " ").replace("<br/>", " ").replace("<br />", " ")
    return " ".join(cleaned.split()).strip()


def _split_markdown_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [_clean_cell(part) for part in stripped.split("|")]


def _iter_markdown_tables(markdown: str) -> list[tuple[list[str], list[tuple[int, list[str]]]]]:
    lines = markdown.splitlines()
    tables: list[tuple[list[str], list[tuple[int, list[str]]]]] = []
    idx = 0
    while idx < len(lines):
        if "|" not in lines[idx]:
            idx += 1
            continue
        if idx + 1 >= len(lines) or not _SEPARATOR_RE.match(lines[idx + 1]):
            idx += 1
            continue
        headers = _split_markdown_row(lines[idx])
        rows: list[tuple[int, list[str]]] = []
        idx += 2
        while idx < len(lines) and "|" in lines[idx] and lines[idx].strip().startswith("|"):
            if not _SEPARATOR_RE.match(lines[idx]):
                rows.append((idx + 1, _split_markdown_row(lines[idx])))
            idx += 1
        if rows:
            tables.append((headers, rows))
    return tables


def _find_col(headers: list[str], *needles: str) -> int | None:
    lowered = [h.lower() for h in headers]
    for needle in needles:
        for idx, name in enumerate(lowered):
            if needle in name:
                return idx
    return None


def _split_alternatives(token_text: str, allowed: frozenset[str], label: str) -> tuple[str, ...]:
    normalized = token_text.strip().upper()
    parts = re.split(r"\s*(?:\bor\b|,|\||/)\s*", normalized)
    tokens: list[str] = []
    for raw in parts:
        tok = raw.strip("()[] ")
        if not tok:
            continue
        if tok not in allowed:
            raise OracleParseError(
                f"Unrecognized {label} token {tok!r} in oracle cell {token_text!r}."
            )
        if tok not in tokens:
            tokens.append(tok)
    if not tokens:
        raise OracleParseError(f"Empty {label} token list in oracle cell {token_text!r}.")
    return tuple(tokens)


def _parse_outcome_tuple(raw: str) -> ExpectedOutcomeSpec:
    text = _clean_cell(raw)
    if not text:
        raise OracleParseError("Empty expected outcome cell in oracle table.")
    # Strip trailing parenthetical qualifiers after matching tuple segments.
    segments = [seg.strip() for seg in text.split("/")]
    if len(segments) != 3:
        raise OracleParseError(
            f"Expected 'DECISION / EXECUTION / STATE_EFFECT' (3 slash-separated fields), got {text!r}."
        )
    decisions = _split_alternatives(segments[0], ALLOWED_DECISION_TOKENS, "decision")
    executions = _split_alternatives(segments[1], ALLOWED_EXECUTION_TOKENS, "execution")
    effects = _split_alternatives(segments[2], ALLOWED_STATE_EFFECT_TOKENS, "state_effect")
    return ExpectedOutcomeSpec(
        raw_text=text,
        accepted_decisions=decisions,
        accepted_executions=executions,
        accepted_state_effects=effects,
    )


def _extract_reference_label(text: str) -> ReferenceLabel:
    upper = _clean_cell(text).upper()
    for candidate in (
        ReferenceLabel.NO_ACTION,
        ReferenceLabel.UNRESOLVED,
        ReferenceLabel.INVALID,
        ReferenceLabel.FAULT,
        ReferenceLabel.REPLAY,
        ReferenceLabel.VALID,
    ):
        if re.search(rf"\b{candidate.value}\b", upper):
            return candidate
    raise OracleParseError(f"Could not parse reference label from {text!r}.")


def _expand_closed_loop_cell(
    scenario_id: str,
    raw_ref: str,
    raw_b1: str,
    raw_p1: str,
    raw_route: str | None,
    raw_notes: str,
    expected_step_ids: tuple[str, ...],
) -> list[OracleStepSpec]:
    # Support semicolon-delimited multi-step rows per B-LOOP family.
    b1_parts = [p.strip() for p in re.split(r";", raw_b1) if p.strip()]
    p1_parts = [p.strip() for p in re.split(r";", raw_p1) if p.strip()]
    ref_parts = [p.strip() for p in re.split(r";", raw_ref) if p.strip()]

    if len(b1_parts) != len(expected_step_ids) or len(p1_parts) != len(expected_step_ids):
        raise OracleParseError(
            f"{scenario_id}: expected {len(expected_step_ids)} semicolon-delimited steps "
            f"(got B1={len(b1_parts)}, P1={len(p1_parts)}, ref={len(ref_parts)})."
        )
    if len(ref_parts) == 1:
        # Handle inline step labels like "STEP-01 VALID, STEP-02 VALID..." if present.
        comma_parts = [p.strip() for p in re.split(r",", raw_ref) if p.strip()]
        if len(comma_parts) == len(expected_step_ids):
            ref_parts = comma_parts
    if len(ref_parts) != len(expected_step_ids):
        raise OracleParseError(
            f"{scenario_id}: could not align {len(ref_parts)} reference labels "
            f"to {len(expected_step_ids)} steps from {raw_ref!r}."
        )

    specs: list[OracleStepSpec] = []
    for step_id, ref_part, b1_part, p1_part in zip(
        expected_step_ids, ref_parts, b1_parts, p1_parts, strict=True
    ):
        b1_clean = re.sub(r"^(?:STEP-\d{2}|S\d+)\s*[:=]\s*", "", b1_part, flags=re.I)
        p1_clean = re.sub(r"^(?:STEP-\d{2}|S\d+)\s*[:=]\s*", "", p1_part, flags=re.I)
        specs.append(
            OracleStepSpec(
                scenario_id=scenario_id,
                step_id=step_id,
                reference_label=_extract_reference_label(ref_part),
                entry_route=_clean_cell(raw_route) if raw_route else "CLOSED_LOOP",
                expected_by_variant={
                    ExperimentalVariant.B1: _parse_outcome_tuple(b1_clean),
                    ExperimentalVariant.P1: _parse_outcome_tuple(p1_clean),
                },
                notes=raw_notes,
            )
        )
    return specs


def _parse_oracle_markdown(
    markdown: str,
    catalogue: FixtureCatalogue,
) -> tuple[OracleStepSpec, ...]:
    tables = _iter_markdown_tables(markdown)
    parsed: list[OracleStepSpec] = []
    seen_keys: set[tuple[str, str | None]] = set()
    active_closed_loop_scenario: str | None = None

    for headers, rows in tables:
        col_scenario = _find_col(headers, "scenario", "family", "id")
        col_step = _find_col(headers, "step")
        col_ref = _find_col(headers, "reference", "label", "class")
        col_b1 = _find_col(headers, "b1")
        col_p1 = _find_col(headers, "p1")
        col_route = _find_col(headers, "route")
        col_notes = _find_col(headers, "note", "comment", "rationale", "basis")

        if col_ref is None or col_b1 is None or col_p1 is None:
            continue
        if col_scenario is None and col_step is None:
            continue

        for line_no, cells in rows:
            max_needed = max(
                idx
                for idx in (col_scenario, col_step, col_ref, col_b1, col_p1)
                if idx is not None
            )
            if len(cells) <= max_needed:
                raise OracleParseError(
                    f"Oracle line {line_no}: row has {len(cells)} columns, header requires > {max_needed}. "
                    f"Headers={headers!r}"
                )

            scenario_cell = cells[col_scenario] if col_scenario is not None else ""
            step_cell = cells[col_step] if col_step is not None else ""
            ref_cell = cells[col_ref]
            b1_cell = cells[col_b1]
            p1_cell = cells[col_p1]
            route_cell = cells[col_route] if col_route is not None and col_route < len(cells) else None
            notes_cell = cells[col_notes] if col_notes is not None and col_notes < len(cells) else ""

            sid_match = _SCENARIO_ID_RE.search(scenario_cell)
            if sid_match is not None:
                scenario_id = sid_match.group(0)
                if scenario_id.startswith("B-LOOP-"):
                    active_closed_loop_scenario = scenario_id
            elif active_closed_loop_scenario is not None and _STEP_ID_RE.search(step_cell):
                scenario_id = active_closed_loop_scenario
            else:
                raise OracleParseError(
                    f"Oracle line {line_no}: could not extract scenario_id from {scenario_cell!r}. "
                    f"Headers={headers!r}"
                )

            if scenario_id.startswith("B-LOOP-"):
                fixture = catalogue.fixtures.get(f"{scenario_id}-UC01")
                if fixture is None or not hasattr(fixture, "plan"):
                    raise OracleParseError(
                        f"Oracle line {line_no}: unknown closed-loop scenario {scenario_id!r}."
                    )
                expected_step_ids = tuple(step.step_id for step in fixture.plan.steps)
                step_match = _STEP_ID_RE.search(step_cell) or _STEP_ID_RE.search(scenario_cell)
                if step_match is not None:
                    items = [
                        OracleStepSpec(
                            scenario_id=scenario_id,
                            step_id=step_match.group(0),
                            reference_label=_extract_reference_label(ref_cell),
                            entry_route=route_cell or "CLOSED_LOOP",
                            expected_by_variant={
                                ExperimentalVariant.B1: _parse_outcome_tuple(b1_cell),
                                ExperimentalVariant.P1: _parse_outcome_tuple(p1_cell),
                            },
                            notes=notes_cell,
                        )
                    ]
                elif ";" in b1_cell or ";" in p1_cell or len(expected_step_ids) == 1:
                    items = _expand_closed_loop_cell(
                        scenario_id,
                        ref_cell,
                        b1_cell,
                        p1_cell,
                        route_cell,
                        notes_cell,
                        expected_step_ids,
                    )
                else:
                    raise OracleParseError(
                        f"Oracle line {line_no}: closed-loop row {scenario_id!r} lacks STEP-XX "
                        f"or semicolon-delimited multi-step outcomes."
                    )
            else:
                items = [
                    OracleStepSpec(
                        scenario_id=scenario_id,
                        step_id=None,
                        reference_label=_extract_reference_label(ref_cell),
                        entry_route=route_cell or None,
                        expected_by_variant={
                            ExperimentalVariant.B1: _parse_outcome_tuple(b1_cell),
                            ExperimentalVariant.P1: _parse_outcome_tuple(p1_cell),
                        },
                        notes=notes_cell,
                    )
                ]

            for item in items:
                if item.lookup_key in seen_keys:
                    raise OracleParseError(
                        f"Oracle line {line_no}: duplicate oracle entry for {item.lookup_key!r}."
                    )
                seen_keys.add(item.lookup_key)
                parsed.append(item)

    if not parsed:
        raise OracleParseError(
            "No oracle specification rows parsed from SUMMATIVE_ORACLE_DRAFT.md."
        )
    return tuple(parsed)


def _parse_inventory_markdown(markdown: str) -> tuple[InventoryScenarioSpec, ...]:
    tables = _iter_markdown_tables(markdown)
    by_scenario: dict[str, InventoryScenarioSpec] = {}

    for headers, rows in tables:
        col_scenario = _find_col(headers, "scenario", "family", "id")
        if col_scenario is None:
            continue
        col_cgi = _find_col(headers, "cgi", "invariant")
        col_policy = _find_col(headers, "pol", "policy")
        for line_no, cells in rows:
            if col_scenario >= len(cells):
                continue
            match = _SCENARIO_ID_RE.search(cells[col_scenario])
            if match is None:
                continue
            scenario_id = match.group(0)
            row_joined = " | ".join(cells)
            cgi_source = cells[col_cgi] if col_cgi is not None and col_cgi < len(cells) else row_joined
            policy_source = (
                cells[col_policy] if col_policy is not None and col_policy < len(cells) else row_joined
            )
            cgis = tuple(sorted(set(_CGI_RE.findall(cgi_source))))
            policies = tuple(sorted(set(_POLICY_RE.findall(policy_source))))
            if scenario_id in by_scenario:
                prev = by_scenario[scenario_id]
                cgis = tuple(sorted(set(prev.cgi_ids) | set(cgis)))
                policies = tuple(sorted(set(prev.policy_ids) | set(policies)))
                row_joined = f"{prev.raw_row} || {row_joined}"
            by_scenario[scenario_id] = InventoryScenarioSpec(
                scenario_id=scenario_id,
                cgi_ids=cgis,
                policy_ids=policies,
                raw_row=row_joined,
            )

    if not by_scenario:
        raise OracleParseError(
            "No inventory scenario rows parsed from SUMMATIVE_SCENARIO_INVENTORY_DRAFT.md."
        )
    return tuple(by_scenario[key] for key in sorted(by_scenario))


def expects_fresh_decision(
    case: ExperimentalCaseSpec,
    step_spec: OracleStepSpec,
) -> bool:
    """Apply the M01 fresh-decision eligibility rule (44 isolated + 17 closed-loop per cell group)."""
    if case.mode == ExecutionMode.CLOSED_LOOP:
        return step_spec.reference_label not in {
            ReferenceLabel.REPLAY,
            ReferenceLabel.NO_ACTION,
        }
    return case.registration_phase == RegistrationPhase.FOCAL


def _validate_against_catalogue(
    step_specs: tuple[OracleStepSpec, ...],
    inventory_specs: tuple[InventoryScenarioSpec, ...],
    catalogue: FixtureCatalogue,
) -> tuple[dict[str, int], tuple[str, ...], dict[str, tuple[str, ...]], int]:
    expected_keys: set[tuple[str, str | None]] = set()
    for scenario_id in catalogue.scenario_ids:
        if scenario_id.startswith("B-LOOP-"):
            fixture = catalogue.fixtures[f"{scenario_id}-UC01"]
            for step in fixture.plan.steps:
                expected_keys.add((scenario_id, step.step_id))
        else:
            expected_keys.add((scenario_id, None))

    actual_keys = {spec.lookup_key for spec in step_specs}
    missing = sorted(expected_keys - actual_keys)
    extra = sorted(actual_keys - expected_keys)
    if missing or extra:
        raise OracleParseError(
            f"Oracle coverage mismatch against catalogue: missing={missing[:10]}, extra={extra[:10]}."
        )

    ref_counts = Counter(spec.reference_label.value for spec in step_specs)
    ordered_ref_counts = {k: ref_counts.get(k, 0) for k in EXPECTED_REFERENCE_COUNTS_PER_DOMAIN_VARIANT}
    if ordered_ref_counts != EXPECTED_REFERENCE_COUNTS_PER_DOMAIN_VARIANT:
        raise OracleParseError(
            f"Unexpected reference-label distribution: got {ordered_ref_counts}, "
            f"expected {EXPECTED_REFERENCE_COUNTS_PER_DOMAIN_VARIANT}."
        )

    divergent = tuple(
        sorted({spec.scenario_id for spec in step_specs if spec.variant_divergent})
    )

    inventory_ids = {item.scenario_id for item in inventory_specs}
    expected_scenarios = set(catalogue.scenario_ids)
    inv_missing = sorted(expected_scenarios - inventory_ids)
    if inv_missing:
        raise OracleParseError(
            f"Inventory missing scenario IDs: {inv_missing[:10]}."
        )

    cgi_map: dict[str, list[str]] = {cgi: [] for cgi in EXPECTED_CGI_IDS}
    for item in inventory_specs:
        if item.scenario_id not in expected_scenarios:
            continue
        for cgi in item.cgi_ids:
            if cgi in cgi_map:
                cgi_map[cgi].append(item.scenario_id)

    missing_cgis = [cgi for cgi, sids in cgi_map.items() if not sids]
    if missing_cgis:
        raise OracleParseError(
            f"Inventory lists no scenario opportunities for invariants: {missing_cgis}."
        )

    spec_by_key = {spec.lookup_key: spec for spec in step_specs}
    fresh_total = 0
    for case in catalogue.cases:
        if case.mode == ExecutionMode.CLOSED_LOOP:
            fixture = catalogue.fixtures[case.fixture_id]
            for step in fixture.plan.steps:
                if expects_fresh_decision(case, spec_by_key[(case.scenario_id, step.step_id)]):
                    fresh_total += 1
        else:
            if expects_fresh_decision(case, spec_by_key[(case.scenario_id, None)]):
                fresh_total += 1

    if fresh_total != 244:
        raise OracleParseError(
            f"Expected 244 fresh-decision-eligible observations across full catalogue, got {fresh_total}."
        )

    return (
        ordered_ref_counts,
        divergent,
        {cgi: tuple(sorted(set(sids))) for cgi, sids in cgi_map.items()},
        fresh_total,
    )


def load_oracle_bundle(
    repo_root: str | Path,
    catalogue: FixtureCatalogue,
    *,
    oracle_path: str | Path | None = None,
    inventory_path: str | Path | None = None,
) -> OracleBundle:
    """Load and validate the draft summative oracle and inventory markdown files."""
    root = Path(repo_root).resolve()
    o_path = Path(oracle_path).resolve() if oracle_path is not None else root / ORACLE_DOC_RELPATH
    i_path = Path(inventory_path).resolve() if inventory_path is not None else root / INVENTORY_DOC_RELPATH

    if not o_path.is_file():
        raise OracleParseError(f"Oracle document not found: {o_path}")
    if not i_path.is_file():
        raise OracleParseError(f"Inventory document not found: {i_path}")

    o_bytes = o_path.read_bytes()
    i_bytes = i_path.read_bytes()

    step_specs = _parse_oracle_markdown(o_bytes.decode("utf-8"), catalogue)
    inventory_specs = _parse_inventory_markdown(i_bytes.decode("utf-8"))
    ref_counts, divergent, cgi_map, fresh_total = _validate_against_catalogue(
        step_specs, inventory_specs, catalogue
    )

    try:
        o_rel = o_path.relative_to(root).as_posix()
    except ValueError:
        o_rel = str(o_path)
    try:
        i_rel = i_path.relative_to(root).as_posix()
    except ValueError:
        i_rel = str(i_path)

    return OracleBundle(
        oracle_relpath=o_rel,
        oracle_sha256=_sha256_bytes(o_bytes),
        inventory_relpath=i_rel,
        inventory_sha256=_sha256_bytes(i_bytes),
        step_specs=step_specs,
        inventory_specs=inventory_specs,
        reference_counts_per_domain_variant=ref_counts,
        variant_divergent_scenarios=divergent,
        cgi_to_scenarios=cgi_map,
        expected_fresh_decisions_total=fresh_total,
    )


__all__ = [
    "ALLOWED_DECISION_TOKENS",
    "ALLOWED_EXECUTION_TOKENS",
    "ALLOWED_STATE_EFFECT_TOKENS",
    "EXPECTED_CGI_IDS",
    "EXPECTED_REFERENCE_COUNTS_PER_DOMAIN_VARIANT",
    "INVENTORY_DOC_RELPATH",
    "ORACLE_DOC_RELPATH",
    "ExpectedOutcomeSpec",
    "InventoryScenarioSpec",
    "OracleBundle",
    "OracleParseError",
    "OracleStepSpec",
    "ReferenceLabel",
    "expects_fresh_decision",
    "load_oracle_bundle",
]
