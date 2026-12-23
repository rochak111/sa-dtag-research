# SA-DTAG Summative Evaluation Protocol

## Document Control

- Protocol version: v0.1-draft
- Research phase: 04.06.01
- Status: Draft pending independent review
- Architecture version: v1.0-rc.1
- Prototype checkpoint: v0.5.0-prototype
- Prototype commit: 6bd674e9989fe7bea4f527910ae0758b334d94ec
- Evaluation methodology: Artificial summative evaluation
- Data classification: Synthetic only

## 1. Evaluation Objective

Evaluate the functional behavior and architectural contribution
of SA-DTAG through controlled comparative synthetic experiments.

The primary comparative objective is to assess the incremental
effect of enhanced inbound governance while preserving shared
architectural and safety controls.

## 2. Research Question Alignment

RQ4:
Evaluate policy governance, authorization, restriction handling
and uncertainty-aware decisions.

RQ5:
Evaluate state separation, execution enforcement, integrity,
autonomy-related controls and accountability.

RQ6:
Evaluate architectural conformance and configurable reuse
across two healthcare contexts using matched scenarios.

## 3. Experimental Configurations

B1 is the researcher-defined safety-enabled active comparator.

P1 retains the shared B1 implementation and introduces six
additional enhanced inbound governance rules.

B1 contains 22 executable rules.
P1 contains 28 executable rules.

Both configurations use the same shared evaluation engine,
personalization, gamification, persistence, domain definitions
and execution infrastructure.

B1 is not an intentionally unsafe implementation or a
reproduction of a particular published system.

## 4. Experimental Modes

### Mode A: Isolated Governance Evaluation

Both variants receive equivalent initial states, requests,
supporting registry information and controlled timestamps.

Evaluate decision correctness, execution outcomes,
state effects and traceability.

### Mode B: Closed-Loop Simulation

Both variants receive equivalent initial states and
predefined external event sequences.

Internal state trajectories may diverge as a consequence
of different governance decisions.

Evaluate adaptive recommendation behavior, state integrity,
replay handling and longitudinal governance behavior.

## 5. Healthcare Contexts

UC01:
Type 2 diabetes engagement support.

UC02:
Home-based post-stroke rehabilitation engagement support.

Semantically equivalent scenarios should be matched across
domains wherever the configured requirements permit.

## 6. Experimental Controls

- Use separate initialized runtime databases for each run.
- Use identical initial conditions within each B1/P1 pair.
- Use identical external inputs and simulation timestamps.
- Preserve common architectural components.
- Record policy, domain and fixture configuration digests.
- Record all relevant software and execution environment versions.
- Preserve original outputs, including unexpected outcomes.

## 7. Independent Expected Outcomes

Expected outcomes must be specified independently of the
governance implementation and reviewed before summative execution.

The evaluation will distinguish between:

1. Variant-specific expected behavior under declared policies.
2. Common architectural safety and integrity requirements.
3. Independently labeled valid and invalid protected operations.

A variant may conform to its configured policies while still
accepting an operation classified as invalid under the common
reference safety criteria.

These measures must not be conflated.

## 8. Candidate Evaluation Measures

- Governance decision conformance.
- Execution conformance.
- Invalid protected-operation acceptance.
- Legitimate operation acceptance.
- Uncertainty-handling correctness.
- State integrity and governance-invariant violations.
- Decision and execution trace completeness.
- Processing overhead.
- Cross-domain configurability and component reuse.

Final definitions, denominators, aggregation methods and
repetition counts remain subject to independent review and freeze.

## 9. Experimental Failure Handling

Blocked and quarantined operations are valid observable outcomes.

Unexpected exceptions and unavailable execution dependencies
must be recorded separately.

Schema-level rejection must be distinguished from rejection by
an evaluated governance policy.

Failed runs must not be silently excluded or replaced with
successful results.

## 10. Experimental Separation

Existing development fixtures, automated tests and prototype
demonstrations constitute formative technical verification.

They must not be presented as independent summative findings.

Pilot runs may identify necessary corrections before the
experimental freeze.

Changes after the freeze require documented deviations and
appropriate treatment of affected experimental results.

## 11. Analysis and Reporting

Preserve raw structured experimental results.

Use Python and Pandas for reproducible data processing.

Use Matplotlib for publication-quality quantitative figures.

Report absolute counts and explicit denominators alongside
comparative rates.

Report unexpected and unfavorable results.

## 12. Research Boundaries

The experimental units are engineered synthetic scenarios,
not real patients or representative clinical populations.

The evaluation does not establish clinical effectiveness,
patient behavior, therapeutic outcomes or deployment readiness.

## 13. Pending Approval

- Final scenario inventory.
- Independent expected outcome specification.
- Metric definitions and denominators.
- Execution and repetition plan.
- Experimental environment and configuration manifest.
- Collaborator review.
- Formal summative experimental freeze.

No summative experimental results have been generated.
