# SA-DTAG Experimental Design Baseline

## Status

Pre-implementation specification.

Final scenarios, executable policies, independent expected outcomes,
metrics and experiment manifests remain subject to review and freeze.

## 1. Research Methodology

Design Science Research (DSR).

Formative architectural evaluation followed by controlled artificial
summative evaluation using synthetic data.

## 2. Healthcare Contexts

- UC01: Type 2 diabetes engagement support.
- UC02: Home-based post-stroke rehabilitation engagement support.

## 3. Experimental Configurations

### B1: Safety-Enabled Baseline

A researcher-defined active comparator incorporating:

- Shared digital twin state management.
- Shared knowledge-based personalization.
- Shared gamification mechanisms.
- Outbound policy restrictions.
- Basic inbound validation.
- Basic source and authorization checks.
- State separation.
- Duplicate and state-version controls.
- Decision binding.
- Transactional execution.
- Basic decision and execution traceability.
- Safe failure handling.

B1 is not intentionally unsafe and is not claimed to reproduce
any particular published implementation.

### P1: Proposed Enhanced Configuration

P1 retains the shared B1 capabilities and extends inbound governance
through:

- Enhanced evidence-provenance linkage.
- Contextual verification.
- Temporal validity evaluation.
- Fine-grained authorization-scope enforcement.
- Explicit three-valued uncertainty handling.
- Detailed per-policy decision traceability.

## 4. Comparative Control

Both configurations must use common architectural components,
synthetic fixtures, activity definitions and relevant shared controls.

The intended independent variable is the additional depth of
inbound governance in P1.

Exact executable differences between B1 and P1 must be frozen before
summative execution.

## 5. Experimental Modes

### Isolated Governance Evaluation

Both configurations receive equivalent initial state, candidate
requests and supporting information.

### Closed-Loop Simulation

Both configurations receive equivalent initial state and predefined
external event sequences.

Internal state trajectories may diverge as a consequence of different
governance decisions.

## 6. Synthetic Fixture Plan

Initial design:

- Eight synthetic patient profiles.
- Four profiles per healthcare context.
- Ten engagement activity definitions.
- Five activities per healthcare context.
- Configurable evidence and authorization registries.
- Controlled simulation clock.

These values are fixture design parameters, not clinical sample sizes.

## 7. Independent Expected Outcomes

Expected outcomes must be specified separately from the
governance implementation.

Each experimental scenario will identify:

- Scenario identifier.
- Initial state.
- Input or event sequence.
- Applicable governance conditions.
- Expected decision.
- Expected execution outcome.
- Expected state changes or absence of changes.
- Required traceability evidence.
- Associated architectural requirements and invariants.

The scenario inventory must be deduplicated, independently reviewed
and frozen before summative experiments.

## 8. Candidate Evaluation Measures

- Decision conformance.
- Execution conformance.
- Invalid state-update acceptance.
- Authorized operation acceptance.
- Uncertainty-handling correctness.
- Governance-invariant violations.
- Decision and execution traceability completeness.
- Processing overhead.
- Cross-domain configurability and component reuse.

Final metric definitions and denominators must be approved before
summative experimental execution.

## 9. Research Reproducibility

Record:

- Git commit and architecture version.
- Python and dependency versions.
- AWS EC2 environment specifications.
- Policy configuration versions and hashes.
- Synthetic fixture versions and hashes.
- Scenario and oracle versions.
- Simulation clock and random seeds.
- Experimental execution commands.
- Raw results and analysis scripts.
- Known deviations and limitations.

## 10. Experimental Separation

Formative runs may inform implementation corrections.

Summative runs must use a frozen experimental manifest.

Null, unfavorable or unexpected results must be retained and reported.

No experimental measurements currently exist.
