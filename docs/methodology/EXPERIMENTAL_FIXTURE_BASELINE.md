# SA-DTAG Experimental Fixture Baseline

## Document Control

- Architecture: SA-DTAG v1.0-rc.1
- Research phase: 04.06.05
- Status: Structurally verified experimental fixture draft
- Proposed checkpoint: v0.6.0-experiment-fixtures
- Prototype checkpoint: v0.5.0-prototype
- Prototype commit: 6bd674e9989fe7bea4f527910ae0758b334d94ec
- Independent methodological review: Pending
- Summative experimental freeze: Pending
- Summative experimental execution: Not performed

## 1. Implementation Scope

This checkpoint establishes deterministic synthetic experimental
inputs for the controlled comparative evaluation of SA-DTAG.

The verified functional prototype remains unchanged.

The fixture infrastructure reuses the existing domain configurations,
registry contracts, persistence repositories and simulation interfaces.

Each experimental run requires a newly initialized isolated database.

The experimental variant is excluded from the fixture definition.

## 2. Experimental Inventory

| Scenario group | Families | Domain-specific fixtures | B1/P1 cells |
|----------------|----------|--------------------------|-------------|
| Outbound governance | 14 | 28 | 56 |
| Shared inbound governance | 15 | 30 | 60 |
| Enhanced inbound governance | 13 | 26 | 52 |
| Execution enforcement | 14 | 28 | 56 |
| Closed-loop simulation | 7 | 14 | 28 |
| Total | 63 | 126 | 252 |

Healthcare contexts:

- UC01: Type 2 diabetes engagement support.
- UC02: Home-based post-stroke rehabilitation engagement support.

Experimental configurations:

- B1: 22 executable rules.
- P1: 28 executable rules.
- Shared rules: 22.
- Enhanced P1-only rules: 6.

## 3. Planned Observation Inventory

Per healthcare context and experimental variant:

- Isolated focal steps: 56.
- Closed-loop focal steps: 19.
- Total focal steps: 75.
- Newly expected registered decisions: 61.

Across both domains and variants:

- Planned scenario-domain-variant cells: 252.
- Planned focal-step observations: 300.
- Newly expected registered decisions: 244.

These numbers describe experimental design coverage.

They are not observed experimental results or clinical sample sizes.

## 4. Fixture Implementation

The experimental fixture modules are located under
src/sa_dtag/simulation/:

- experimental_fixtures.py
- experimental_outbound.py
- experimental_inbound.py
- experimental_enhanced.py
- experimental_enforcement.py
- experimental_closed_loop.py

The preparation infrastructure verifies the development dataset,
constructs schema-valid experimental inputs and initializes
independent transactional databases.

Intentional missing records, invalid bindings, conflicting
information and other adverse conditions are preserved.

The original validated development dataset is not modified.

## 5. Execution Separation

Fixture construction does not evaluate governance policies,
execute protected operations or produce experimental observations.

The existing formative prototype demonstration remains
separate from the planned summative evaluation.

Fault-injection markers describe future controlled harness actions.

Setup operations must be performed through the actual prototype
interfaces rather than fabricated state snapshots or decisions.

Historical approvals and replayed execution records must remain
distinct from new focal governance decisions and protected effects.

## 6. Formative Verification

At this checkpoint, the complete automated regression suite
contains 1184 passing tests.

The 160 additional tests since v0.5.0-prototype verify
experimental fixture initialization, structural conditions,
database isolation, deterministic construction and scenario coverage.

Structural fixture verification does not establish the outcome
of the future summative experiments.

## 7. Draft Experimental Documents

The following documents remain subject to independent review:

- SUMMATIVE_EVALUATION_PROTOCOL_DRAFT.md
- SUMMATIVE_SCENARIO_INVENTORY_DRAFT.md
- SUMMATIVE_ORACLE_DRAFT.md
- SUMMATIVE_METRICS_DRAFT.md

The oracle defines expected variant-specific behavior and
common reference safety classifications.

Expected outcomes must not be replaced merely because
observed formative or summative behavior differs.

All necessary corrections must be transparently documented
and reviewed before the experimental freeze.

## 8. Reproducibility Manifest

The draft fixture manifest records:

- Prototype checkpoint identity.
- Development dataset manifest digest.
- Configuration and source file digests.
- Experimental specification document digests.
- Unique scenario-domain fixture identities.
- Initial seed digests.
- Fixture and closed-loop plan digests.
- Planned observation and denominator inventories.

The manifest is reproducible using:

python scripts/generate_experimental_fixture_manifest.py --check

It is an experimental preparation manifest, not the final
summative experimental freeze manifest.

## 9. Remaining Research Work

- 04.06.06: Experimental execution harness.
- 04.06.07: Raw result collection and validation infrastructure.
- 04.06.08: Evaluation preparation checkpoint.
- 04.07: Formative pilot, independent review and experimental freeze.
- 04.08: Summative functional and runtime experiments.
- 05: Comparative analysis and publication-quality visualization.
- 06: Manuscript completion and author review.
- 07: Submission preparation.

## 10. Research Boundaries

The research uses synthetic data exclusively.

No claims of clinical validation, clinical effectiveness,
patient health improvement or production deployment readiness
are established by this checkpoint.
