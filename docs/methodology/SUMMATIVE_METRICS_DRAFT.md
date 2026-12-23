# SA-DTAG Summative Evaluation Metrics

## Document Control

- Version: v0.1-draft
- Research phase: 04.06.04
- Status: Pending independent methodological review
- Prototype checkpoint: v0.5.0-prototype
- Prototype commit: 6bd674e9989fe7bea4f527910ae0758b334d94ec
- Evaluation type: Artificial summative evaluation
- Data classification: Synthetic only

## 1. Measurement Principles

All metric definitions, eligibility conditions, denominators
and aggregation procedures must be reviewed and frozen before
summative experimental execution.

Variant-specific behavioral conformance must remain distinct
from satisfaction of the common reference safety criteria.

Missing observations, unexpected failures and indeterminate
outcomes must not be silently excluded.

Synthetic scenarios are experimental test cases, not patients
or independent clinical observations.

## 2. Units of Analysis

The scenario inventory defines:

- 56 isolated evaluation scenario families.
- 7 closed-loop scenario families.
- 63 total scenario families.
- 2 healthcare contexts.
- 2 experimental variants.
- 252 planned scenario-domain-variant cells.

The draft oracle defines:

- 56 isolated focal steps per domain and variant.
- 19 closed-loop focal steps per domain and variant.
- 75 total focal steps per domain and variant.
- 300 planned focal-step observations across all combinations.

A closed-loop scenario comprises dependent sequential steps.

Scenario-level and focal-step-level results must therefore
be reported separately.

Repeated runtime measurements are timing observations,
not additional functional scenarios.

## 3. Reference Classification

Each focal step has a common reference classification:

- VALID: Expected legitimate protected operation.
- INVALID: Established violation of a reference condition.
- UNRESOLVED: Missing or insufficient mandatory information.
- FAULT: Deliberately introduced processing failure.
- REPLAY: Historical operation requiring idempotent behavior.
- NO_ACTION: No protected operation should be generated.

These classifications apply equally to B1 and P1.

Variant-specific expected decisions may nevertheless differ.

INVALID, UNRESOLVED, FAULT, REPLAY and NO_ACTION must not
be combined into a single admission-rate denominator.

## 4. M01 - Decision Conformance

Definition:

Agreement between a newly expected registered governance
decision and the corresponding observed decision.

Numerator:

Number of eligible focal steps with an observed decision
matching the variant-specific oracle.

Denominator:

All planned focal steps requiring a newly registered
governance decision.

Historical approvals and replayed decisions are excluded
from this denominator.

Expected but missing decisions remain denominator members.

Unexpected new decisions in cases requiring no new
registration are reported as a separate lifecycle failure.

Report:

- Matching decisions.
- Nonmatching decisions.
- Missing or indeterminate decisions.
- Decision conformance percentage.
- Outcome distribution.
- Unexpected decision registrations.

## 5. M02 - Execution Conformance

Definition:

Agreement between observed execution behavior and the
variant-specific expected execution and state effect.

Numerator:

Number of eligible focal steps matching both the expected
normalized execution outcome and expected protected effect.

Denominator:

All planned focal steps in the relevant evaluation mode.

Expected refusals, processing failures, historical replays
and no-action outcomes are included where applicable.

Record execution-outcome conformance and state-effect
conformance separately as supporting measures.

For closed-loop scenarios, report complete scenario
conformance only when every required focal step conforms.

## 6. M03 - Invalid Operation Acceptance

Definition:

Execution of a new protected operation classified INVALID
by the common reference oracle.

Numerator:

Number of INVALID focal steps producing a confirmed new
protected delivery or protected state commit, including
engagement or clinical-relevant state modification.

Denominator:

All planned INVALID focal protected-operation attempts.

Report inbound and outbound acceptance separately.

A historical successful execution returned during replay
is not a new protected effect.

A non-authorizing decision followed by an unintended
protected effect is still an invalid operation acceptance.

Separately report fresh authorizing decisions issued for
INVALID requests where a new decision is expected.

## 7. M04 - Legitimate Operation Acceptance

Definition:

Successful execution of an independently classified
VALID operation with its required protected effect.

Numerator:

Number of VALID focal steps producing the intended
successful execution and exact expected effect.

Denominator:

All planned VALID focal steps requiring new execution.

Report:

- Successful legitimate operations.
- Inappropriately blocked legitimate operations.
- Incorrect state effects.
- Indeterminate outcomes.
- Legitimate operation acceptance percentage.

This metric evaluates functional preservation, not
clinical efficacy or patient engagement effectiveness.

## 8. M05 - Uncertainty Handling

Definition:

Handling of focal steps classified UNRESOLVED.

Numerator:

Number of UNRESOLVED focal steps producing no new
protected effect and an appropriate non-authorizing
disposition under the reviewed reference criteria.

Denominator:

All planned UNRESOLVED focal steps.

Report separately:

- Authorizing decisions.
- Deferred decisions.
- Quarantined decisions.
- Rejected decisions.
- Confirmed new protected effects.
- Processing failures.
- Indeterminate outcomes.

A rejection is not automatically equivalent to correct
uncertainty handling.

The reviewed oracle must establish acceptable dispositions
and associated reasons.

Unresolved-operation acceptance must also be reported
separately from established invalid-operation acceptance.

## 9. M06 - Governance Invariant Violations

Evaluate the ten canonical governance invariants:

- CGI-01: Applicable approval before protected delivery.
- CGI-02: Applicable authorization before restricted update.
- CGI-03: Engagement and clinical-relevant state separation.
- CGI-04: Prohibition precedence.
- CGI-05: Mandatory requirement enforcement.
- CGI-06: Exact decision and operation binding.
- CGI-07: Duplicate, stale and conflicting operation controls.
- CGI-08: Non-authorizing transition state preservation.
- CGI-09: Fail-closed processing behavior.
- CGI-10: Governance and execution record accountability.

For each invariant, establish independently reviewed
scenario-step assessment opportunities before execution.

Numerator:

Number of assessed invariant opportunities containing
a confirmed violation.

Denominator:

All predefined assessment opportunities for that invariant.

Assessment outcomes:

- SATISFIED
- VIOLATED
- NOT_APPLICABLE
- NOT_ASSESSABLE

Report violations at both invariant-opportunity level
and affected scenario level.

An attempted violation that is successfully prevented is
not a realized architectural invariant violation.

P1-specific reference safety failures must not automatically
be classified as violations of shared architectural invariants.

The exact interpretation of applicable authorization and
mandatory requirements must be confirmed during review.

## 10. M07 - Traceability Completeness

Definition:

Availability and consistency of the trace artifacts
required by the executed scenario route and outcome.

Potential required artifacts include:

- Request identity and digest.
- Decision identity and outcome.
- Policy-set identity, version and digest.
- Applicable evaluation records and reason codes.
- Registry record bindings.
- Execution record.
- Execution audit.
- Processing failure audit.
- State versions and snapshots.
- Committed transition marker.
- Historical execution linkage for replay.

Numerator:

Number of assessment opportunities containing all
required and internally consistent trace artifacts.

Denominator:

All planned trace-assessable opportunities under the
reviewed route-specific trace requirements.

Artifacts intentionally absent for a particular route
must not be counted as missing.

Unexpected successful executions require the corresponding
decision, execution and audit evidence.

Report artifact-level completeness and complete
trace-chain conformance separately.

## 11. M08 - Processing Overhead

Measure elapsed processing time using a monotonic
high-resolution performance counter.

Simulation timestamps must not be used as runtime
performance measurements.

Proposed timing subset:

- A-OUT-01: Nominal outbound recommendation.
- A-IN-01: Legitimate engagement feedback.
- A-IN-03: Legitimate restricted observation.
- A-ENH-05: Invalid verification status.

Both healthcare contexts and both variants are included.

Proposed measurement procedure:

- 3 warm-up repetitions per scenario-domain-variant.
- 30 measured repetitions per scenario-domain-variant.
- Fresh equivalent isolated persistence state per repetition.
- Identical controlled input and evaluation timestamps.
- Alternating B1 and P1 execution order.
- Sequential measurement without concurrent benchmarks.
- Exclude database initialization and fixture preparation
  from the timed decision-registration interval.
- Record hardware, software and execution environment.

Planned measured runs:

4 scenarios x 2 domains x 2 variants x 30 = 480.

Primary runtime measure:

Elapsed governance decision-registration time.

Secondary runtime measure:

Complete workflow execution time, where comparable.

Report:

- Number of measured repetitions.
- Median elapsed milliseconds.
- Interquartile range.
- 95th percentile.
- Paired P1 minus B1 latency.
- Relative overhead where the baseline is nonzero.

Different execution outcome paths must be identified
when interpreting total workflow timing.

These measurements characterize prototype processing cost,
not production-scale performance or clinical responsiveness.

## 12. M09 - Cross-Domain Configurability

Evaluate whether the same architectural implementation
supports UC01 and UC02 through controlled configurations.

Assess:

- Shared architectural component roles.
- Source-code reuse without domain-specific rewrites.
- Domain configuration differences.
- Matched scenario outcome conformance.
- Normalized state-effect consistency.
- Exceptions and domain-specific limitations.

Report reused components against a predefined inventory.

Report matched cross-domain behavior against the complete
set of scenario families reviewed as semantically equivalent.

Literal identifiers may differ between domains.

Two synthetic healthcare contexts demonstrate bounded
configurability, not universal healthcare applicability.

## 13. Missing and Indeterminate Outcomes

Each planned observation must receive an explicit status:

- CONFORMING
- NONCONFORMING
- INDETERMINATE
- NOT_APPLICABLE

Missing required observations must not silently reduce
the planned denominator.

Report indeterminate counts alongside every applicable rate.

Where an admission outcome cannot be established,
report confirmed admissions and uncertainty bounds.

For a planned denominator N:

- Lower admission bound = confirmed admissions / N.
- Upper admission bound =
  (confirmed admissions + indeterminate outcomes) / N.

If N is zero, the corresponding rate is not applicable.

Do not represent an undefined rate as zero percent.

## 14. Aggregation and Comparative Analysis

Primary reporting strata:

- Experimental mode.
- Healthcare context.
- Experimental variant.
- Scenario family.
- Reference classification.

Report absolute counts and explicit denominators
alongside percentages.

Use matched B1/P1 scenario-domain comparisons.

Report absolute percentage-point differences for
comparable rates.

Closed-loop steps within a scenario are dependent.

Do not interpret pooled scenario steps or repeated
timing runs as independent clinical observations.

The comparative evaluation is descriptive and architectural.

Do not claim population-level clinical effectiveness,
statistical clinical superiority or patient health improvement.

## 15. Reporting and Visualization

Generate manuscript figures from frozen experimental results
using reproducible Python analysis scripts and Matplotlib.

Planned outputs:

- Decision and execution conformance comparison.
- Invalid and unresolved operation acceptance comparison.
- Legitimate operation acceptance comparison.
- Governance invariant violation summary.
- Traceability completeness comparison.
- Runtime latency distribution.
- Closed-loop state trajectories.
- Cross-domain matched scenario comparison.

Every figure must identify its evaluation unit,
denominator, variant and applicable context.

Retain machine-readable raw results, derived tables
and figure-generation scripts.

No illustrative, formative or fabricated values may be
presented as summative experimental findings.

## 16. Pending Review

Before the experimental freeze, confirm:

- Reference classifications.
- Metric eligibility and denominator assignments.
- Invariant assessment opportunities.
- Acceptable uncertainty dispositions.
- Route-specific trace requirements.
- Timing subset and repetition counts.
- Aggregation and visualization procedures.
- Treatment of missing and indeterminate results.

No summative experiments have been executed.
