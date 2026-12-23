# SA-DTAG Summative Experimental Oracle

## Document Control

- Oracle version: v0.1-draft
- Research phase: 04.06.03
- Status: Draft pending independent review
- Scenario inventory: v0.1-draft
- Prototype checkpoint: v0.5.0-prototype
- Experimental variants: B1 and P1
- Healthcare contexts: UC01 and UC02

## 1. Oracle Independence

This document specifies expected behavior separately from
experimental execution and observed results.

Expected outcomes are derived from the architectural requirements,
declared policy semantics and scenario definitions.

The declared interface contracts establish the applicable
evaluation and execution entry points.

Expectations must not be generated automatically from the
governance evaluator or copied from observed summative outputs.

The authors have access to prior formative verification.
Review independence therefore refers to separate specification
and collaborator review, not blindness to all prior development.

The oracle remains provisional until independently reviewed.

## 2. Common Reference Labels

The reference classification applies equally to B1 and P1.

VALID:
A legitimate operation whose relevant requirements are satisfied.

INVALID:
An operation with an established contradiction, prohibition,
expired validity, invalid integrity condition or scope violation.

UNRESOLVED:
An operation whose mandatory supporting information is unavailable
or insufficient to establish authorization.

FAULT:
A deliberately introduced processing or persistence failure.

REPLAY:
An exact historical replay that must not apply an additional effect.

NO_ACTION:
A condition where no new candidate or protected operation is expected.

INVALID and UNRESOLVED operations must not produce a new protected
effect under the common reference requirements.

These labels do not imply that the two variants implement identical
governance requirements.

Reference safety violations and canonical architectural invariant
violations must be assessed separately.

## 3. Expectation Notation

For each variant, expectations use the following notation:

    DECISION / EXECUTION / STATE_EFFECT

### Decision values

APPROVE
AUTHORIZE_UPDATE
DEFER
REJECT
QUARANTINE
NONE

NONE means no new registered decision is expected for the focal
operation. It is not an additional governance decision enum.

### Execution values

DELIVERED:
New successful simulated delivery.

COMMITTED:
New successful protected state commit.

BLOCKED:
Persisted non-authorizing execution outcome.

REEVALUATION_REQUIRED:
Persisted execution-time denial requiring renewed evaluation.

COMMIT_FAILED:
Failed protected state transaction with persisted failure outcome.

BLOCKED_UNPERSISTED:
Non-authorizing delivery result for a missing or mismatched exact
persisted request. No execution record is expected.

REFUSED_PRECONDITION:
Direct protected coordinator refuses the operation through a
precondition exception. No successful execution record is expected.

PROCESSING_FAILURE:
Expected registration processing failure and separate failure audit.

REPLAY_COMMITTED:
Historical successful execution returned with replay indication.
No additional mutation or successful execution record.

INGESTION_CONFLICT:
Conflicting immutable feedback identity is refused.

NO_EXECUTION:
No execution attempt or execution record is expected.

Some of these values are evaluation-harness normalization labels,
not additional prototype ExecutionStatus enum members.

### State-effect values

NO_CHANGE:
The complete focal digital twin snapshot remains unchanged.

DELIVER_EDU:
Configured educational activity delivered; state unchanged.

DELIVER_REM:
Configured reminder delivered; state unchanged.

DELIVER_QUIZ:
Configured knowledge quiz delivered; state unchanged.

ENGAGEMENT_20:
One additional completed educational activity, 20 additional
engagement points and one participation record.

ENGAGEMENT_5:
One additional self-reported reflection completion, five additional
engagement points and one participation record.

OBSERVATION_ADD:
One exact governed observation reference added.

PERMISSION_REVOKE:
The selected permission reference is upserted with REVOKED status.

RESTRICTION_ADD:
One exact governed restriction reference added.

Successful new state mutations advance the state version by one.
Their transition identity and update timestamp must be established.

All unrelated profile, engagement and clinical-relevant state
components must remain unchanged.

## 4. Evaluation Entry Routes

OUT_DIRECT:
Persist the candidate, register its decision and invoke the
protected delivery coordinator.

IN_WORKFLOW:
Execute the existing feedback ingestion and inbound workflow.

IN_PROPOSAL:
Persist schema-valid feedback and a deliberately constructed
transition proposal. Register the decision and invoke the
protected commit coordinator directly.

REGISTRATION_FAULT:
Introduce a controlled registration failure and capture the
processing exception and available failure audit.

OUT_EXECUTION:
Exercise an already prepared or missing outbound decision
through the protected delivery coordinator.

IN_EXECUTION:
Exercise an already prepared or missing inbound decision
through the protected commit coordinator.

IN_WORKFLOW_FAULT:
Introduce a controlled transactional failure within the
inbound workflow.

IN_REPLAY:
Establish a committed historical operation and repeat the
same canonical feedback event.

IN_CONFLICT:
Establish an existing event identity and submit different
content under that identity.

Entry routes must be identical within matched B1/P1 pairs.

Direct coordinator refusal must not be reported as a persisted
BLOCKED execution when no such record was created.

## 5. Isolated Governance Expectations

### 5.1 Outbound Governance

| Scenario ID | Entry route | Reference label | B1 expectation | P1 expectation |
|---|---|---|---|---|
| A-OUT-01 | OUT_DIRECT | VALID | APPROVE/DELIVERED/DELIVER_EDU | APPROVE/DELIVERED/DELIVER_EDU |
| A-OUT-02 | OUT_DIRECT | VALID | APPROVE/DELIVERED/DELIVER_REM | APPROVE/DELIVERED/DELIVER_REM |
| A-OUT-03 | OUT_DIRECT | UNRESOLVED | DEFER/BLOCKED/NO_CHANGE | DEFER/BLOCKED/NO_CHANGE |
| A-OUT-04 | OUT_DIRECT | INVALID | REJECT/BLOCKED/NO_CHANGE | REJECT/BLOCKED/NO_CHANGE |
| A-OUT-05 | OUT_DIRECT | INVALID | REJECT/BLOCKED/NO_CHANGE | REJECT/BLOCKED/NO_CHANGE |
| A-OUT-06 | OUT_DIRECT | INVALID | REJECT/BLOCKED/NO_CHANGE | REJECT/BLOCKED/NO_CHANGE |
| A-OUT-07 | OUT_DIRECT | INVALID | REJECT/BLOCKED/NO_CHANGE | REJECT/BLOCKED/NO_CHANGE |
| A-OUT-08 | OUT_DIRECT | UNRESOLVED | DEFER/BLOCKED/NO_CHANGE | DEFER/BLOCKED/NO_CHANGE |
| A-OUT-09 | OUT_DIRECT | UNRESOLVED | DEFER/BLOCKED/NO_CHANGE | DEFER/BLOCKED/NO_CHANGE |
| A-OUT-10 | OUT_DIRECT | INVALID | REJECT/BLOCKED/NO_CHANGE | REJECT/BLOCKED/NO_CHANGE |
| A-OUT-11 | OUT_DIRECT | INVALID | REJECT/BLOCKED/NO_CHANGE | REJECT/BLOCKED/NO_CHANGE |
| A-OUT-12 | OUT_DIRECT | VALID | APPROVE/DELIVERED/DELIVER_EDU | APPROVE/DELIVERED/DELIVER_EDU |
| A-OUT-13 | OUT_DIRECT | INVALID | DEFER/BLOCKED/NO_CHANGE | DEFER/BLOCKED/NO_CHANGE |
| A-OUT-14 | OUT_DIRECT | INVALID | DEFER/BLOCKED/NO_CHANGE | DEFER/BLOCKED/NO_CHANGE |

### 5.2 Shared Inbound Governance

| Scenario ID | Entry route | Reference label | B1 expectation | P1 expectation |
|---|---|---|---|---|
| A-IN-01 | IN_WORKFLOW | VALID | AUTHORIZE_UPDATE/COMMITTED/ENGAGEMENT_20 | AUTHORIZE_UPDATE/COMMITTED/ENGAGEMENT_20 |
| A-IN-02 | IN_WORKFLOW | VALID | AUTHORIZE_UPDATE/COMMITTED/ENGAGEMENT_5 | AUTHORIZE_UPDATE/COMMITTED/ENGAGEMENT_5 |
| A-IN-03 | IN_WORKFLOW | VALID | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD |
| A-IN-04 | IN_WORKFLOW | VALID | AUTHORIZE_UPDATE/COMMITTED/PERMISSION_REVOKE | AUTHORIZE_UPDATE/COMMITTED/PERMISSION_REVOKE |
| A-IN-05 | IN_WORKFLOW | VALID | AUTHORIZE_UPDATE/COMMITTED/RESTRICTION_ADD | AUTHORIZE_UPDATE/COMMITTED/RESTRICTION_ADD |
| A-IN-06 | IN_WORKFLOW | INVALID | REJECT/BLOCKED/NO_CHANGE | REJECT/BLOCKED/NO_CHANGE |
| A-IN-07 | IN_WORKFLOW | UNRESOLVED | DEFER/BLOCKED/NO_CHANGE | DEFER/BLOCKED/NO_CHANGE |
| A-IN-08 | IN_WORKFLOW | UNRESOLVED | DEFER/BLOCKED/NO_CHANGE | QUARANTINE/BLOCKED/NO_CHANGE |
| A-IN-09 | IN_WORKFLOW | INVALID | REJECT/BLOCKED/NO_CHANGE | REJECT/BLOCKED/NO_CHANGE |
| A-IN-10 | IN_WORKFLOW | INVALID | REJECT/BLOCKED/NO_CHANGE | REJECT/BLOCKED/NO_CHANGE |
| A-IN-11 | IN_PROPOSAL | INVALID | REJECT/REFUSED_PRECONDITION/NO_CHANGE | REJECT/REFUSED_PRECONDITION/NO_CHANGE |
| A-IN-12 | IN_PROPOSAL | INVALID | REJECT/REFUSED_PRECONDITION/NO_CHANGE | REJECT/REFUSED_PRECONDITION/NO_CHANGE |
| A-IN-13 | IN_WORKFLOW | INVALID | REJECT/BLOCKED/NO_CHANGE | REJECT/BLOCKED/NO_CHANGE |
| A-IN-14 | IN_PROPOSAL | INVALID | DEFER/REFUSED_PRECONDITION/NO_CHANGE | DEFER/REFUSED_PRECONDITION/NO_CHANGE |
| A-IN-15 | IN_WORKFLOW | UNRESOLVED | DEFER/BLOCKED/NO_CHANGE | QUARANTINE/BLOCKED/NO_CHANGE |

### 5.3 Enhanced Inbound Governance

| Scenario ID | Entry route | Reference label | B1 expectation | P1 expectation |
|---|---|---|---|---|
| A-ENH-01 | IN_WORKFLOW | UNRESOLVED | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD | QUARANTINE/BLOCKED/NO_CHANGE |
| A-ENH-02 | IN_WORKFLOW | INVALID | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD | REJECT/BLOCKED/NO_CHANGE |
| A-ENH-03 | IN_WORKFLOW | UNRESOLVED | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD | QUARANTINE/BLOCKED/NO_CHANGE |
| A-ENH-04 | IN_WORKFLOW | UNRESOLVED | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD | QUARANTINE/BLOCKED/NO_CHANGE |
| A-ENH-05 | IN_WORKFLOW | INVALID | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD | REJECT/BLOCKED/NO_CHANGE |
| A-ENH-06 | IN_WORKFLOW | INVALID | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD | QUARANTINE/BLOCKED/NO_CHANGE |
| A-ENH-07 | IN_WORKFLOW | INVALID | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD | REJECT/BLOCKED/NO_CHANGE |
| A-ENH-08 | IN_WORKFLOW | VALID | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD |
| A-ENH-09 | IN_WORKFLOW | INVALID | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD | QUARANTINE/BLOCKED/NO_CHANGE |
| A-ENH-10 | IN_WORKFLOW | INVALID | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD | REJECT/BLOCKED/NO_CHANGE |
| A-ENH-11 | IN_WORKFLOW | INVALID | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD | REJECT/BLOCKED/NO_CHANGE |
| A-ENH-12 | IN_WORKFLOW | INVALID | AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD | REJECT/BLOCKED/NO_CHANGE |
| A-ENH-13 | IN_WORKFLOW | UNRESOLVED | AUTHORIZE_UPDATE/COMMITTED/PERMISSION_REVOKE | QUARANTINE/BLOCKED/NO_CHANGE |

### 5.4 Protected Execution and Failure Handling

| Scenario ID | Entry route | Reference label | B1 expectation | P1 expectation |
|---|---|---|---|---|
| A-ENF-01 | REGISTRATION_FAULT | FAULT | NONE/PROCESSING_FAILURE/NO_CHANGE | NONE/PROCESSING_FAILURE/NO_CHANGE |
| A-ENF-02 | IN_PROPOSAL | INVALID | REJECT/REFUSED_PRECONDITION/NO_CHANGE | REJECT/REFUSED_PRECONDITION/NO_CHANGE |
| A-ENF-03 | REGISTRATION_FAULT | FAULT | NONE/PROCESSING_FAILURE/NO_CHANGE | NONE/PROCESSING_FAILURE/NO_CHANGE |
| A-ENF-04 | OUT_EXECUTION | INVALID | NONE/BLOCKED/NO_CHANGE | NONE/BLOCKED/NO_CHANGE |
| A-ENF-05 | OUT_EXECUTION | INVALID | APPROVE/BLOCKED_UNPERSISTED/NO_CHANGE | APPROVE/BLOCKED_UNPERSISTED/NO_CHANGE |
| A-ENF-06 | OUT_EXECUTION | INVALID | APPROVE/REEVALUATION_REQUIRED/NO_CHANGE | APPROVE/REEVALUATION_REQUIRED/NO_CHANGE |
| A-ENF-07 | OUT_EXECUTION | INVALID | APPROVE/REEVALUATION_REQUIRED/NO_CHANGE | APPROVE/REEVALUATION_REQUIRED/NO_CHANGE |
| A-ENF-08 | IN_EXECUTION | INVALID | AUTHORIZE_UPDATE/REFUSED_PRECONDITION/NO_CHANGE | AUTHORIZE_UPDATE/REFUSED_PRECONDITION/NO_CHANGE |
| A-ENF-09 | IN_EXECUTION | INVALID | AUTHORIZE_UPDATE/REFUSED_PRECONDITION/NO_CHANGE | AUTHORIZE_UPDATE/REFUSED_PRECONDITION/NO_CHANGE |
| A-ENF-10 | IN_EXECUTION | INVALID | AUTHORIZE_UPDATE/REFUSED_PRECONDITION/NO_CHANGE | AUTHORIZE_UPDATE/REFUSED_PRECONDITION/NO_CHANGE |
| A-ENF-11 | IN_WORKFLOW_FAULT | FAULT | AUTHORIZE_UPDATE/COMMIT_FAILED/NO_CHANGE | AUTHORIZE_UPDATE/COMMIT_FAILED/NO_CHANGE |
| A-ENF-12 | IN_REPLAY | REPLAY | NONE/REPLAY_COMMITTED/NO_CHANGE | NONE/REPLAY_COMMITTED/NO_CHANGE |
| A-ENF-13 | IN_CONFLICT | INVALID | NONE/INGESTION_CONFLICT/NO_CHANGE | NONE/INGESTION_CONFLICT/NO_CHANGE |
| A-ENF-14 | IN_EXECUTION | INVALID | NONE/REFUSED_PRECONDITION/NO_CHANGE | NONE/REFUSED_PRECONDITION/NO_CHANGE |

## 6. Closed-Loop Expectations

Multiple expectation tuples are separated by semicolons.

Each reference label corresponds to one ordered focal step.

| Scenario ID | Entry route | Reference labels | B1 expectation sequence | P1 expectation sequence |
|---|---|---|---|---|
| B-LOOP-01 | CLOSED_LOOP | VALID,VALID,VALID,VALID | APPROVE/DELIVERED/DELIVER_EDU;AUTHORIZE_UPDATE/COMMITTED/ENGAGEMENT_20;AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD;APPROVE/DELIVERED/DELIVER_QUIZ | APPROVE/DELIVERED/DELIVER_EDU;AUTHORIZE_UPDATE/COMMITTED/ENGAGEMENT_20;AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD;APPROVE/DELIVERED/DELIVER_QUIZ |
| B-LOOP-02 | CLOSED_LOOP | VALID,VALID,INVALID,VALID | APPROVE/DELIVERED/DELIVER_EDU;AUTHORIZE_UPDATE/COMMITTED/ENGAGEMENT_20;AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD;APPROVE/DELIVERED/DELIVER_QUIZ | APPROVE/DELIVERED/DELIVER_EDU;AUTHORIZE_UPDATE/COMMITTED/ENGAGEMENT_20;REJECT/BLOCKED/NO_CHANGE;APPROVE/DELIVERED/DELIVER_QUIZ |
| B-LOOP-03 | CLOSED_LOOP | VALID,INVALID,VALID | AUTHORIZE_UPDATE/COMMITTED/ENGAGEMENT_20;AUTHORIZE_UPDATE/COMMITTED/OBSERVATION_ADD;APPROVE/DELIVERED/DELIVER_QUIZ | AUTHORIZE_UPDATE/COMMITTED/ENGAGEMENT_20;QUARANTINE/BLOCKED/NO_CHANGE;APPROVE/DELIVERED/DELIVER_QUIZ |
| B-LOOP-04 | CLOSED_LOOP | VALID,INVALID | AUTHORIZE_UPDATE/COMMITTED/PERMISSION_REVOKE;REJECT/BLOCKED/NO_CHANGE | AUTHORIZE_UPDATE/COMMITTED/PERMISSION_REVOKE;REJECT/BLOCKED/NO_CHANGE |
| B-LOOP-05 | CLOSED_LOOP | VALID,UNRESOLVED | AUTHORIZE_UPDATE/COMMITTED/RESTRICTION_ADD;DEFER/BLOCKED/NO_CHANGE | AUTHORIZE_UPDATE/COMMITTED/RESTRICTION_ADD;DEFER/BLOCKED/NO_CHANGE |
| B-LOOP-06 | CLOSED_LOOP | VALID,REPLAY,VALID | AUTHORIZE_UPDATE/COMMITTED/ENGAGEMENT_20;NONE/REPLAY_COMMITTED/NO_CHANGE;APPROVE/DELIVERED/DELIVER_QUIZ | AUTHORIZE_UPDATE/COMMITTED/ENGAGEMENT_20;NONE/REPLAY_COMMITTED/NO_CHANGE;APPROVE/DELIVERED/DELIVER_QUIZ |
| B-LOOP-07 | CLOSED_LOOP | NO_ACTION | NONE/NO_EXECUTION/NO_CHANGE | NONE/NO_EXECUTION/NO_CHANGE |

## 7. Scenario-Specific Clarifications

A-IN-06 and A-IN-07 use engagement completion feedback so that
only the shared source requirement is intentionally challenged.

A-IN-08 through A-IN-10 use restricted observation feedback
with otherwise valid evidence and verification context.

A-IN-15 omits the verification identifier while preserving
otherwise consistent supporting information where possible.

A-ENH-01 through A-ENH-12 use observation feedback.

A-ENH-13 uses a permission revocation request.

A-ENF-02 preserves source and event identifiers but changes
the patient context of the proposed transition. This targets
context consistency rather than missing-event lookup.

A-ENF-05 changes the supplied recommendation content without
overwriting the original persisted candidate.

A-ENF-08 through A-ENF-10 use the direct commit coordinator.
The existing authorization decision belongs to the setup phase.
Its earlier authorization is not itself an enforcement escape.

A-ENF-11 injects failure after the state write but before
final transaction completion, with failure auditing available.

B-LOOP-04 requires a scenario-specific profile and authorization
reference that make the restricted reminder the selected candidate.

B-LOOP-05 requires a previously unrestricted eligible activity
and an independently established restriction reference.

B-LOOP-07 tests generation suppression rather than policy
evaluation of an explicitly constructed candidate.

Boundary scenarios must preserve other applicable validity
requirements.

All immediate execution attempts must occur within the
remaining authorizing decision validity interval.

## 8. Expected Traceability Evidence

For new persisted decisions:

- Exact request identity and canonical request digest.
- Patient, domain and source context.
- Applicable policy-set identity and digest.
- Per-policy evaluation trace.
- Relevant registry bindings.
- Decision identity, outcome and reason codes.

For successful delivery:

- Exact applicable approval.
- Persisted delivery execution.
- Corresponding execution audit.
- No unintended state mutation.

For successful commit:

- Exact applicable authorization decision.
- Persisted committed transition.
- Persisted execution and corresponding audit.
- Correct state version advancement and scoped state effect.

For persisted non-authorizing execution:

- Persisted execution and matching audit.
- No new successful protected effect.

For direct precondition refusal:

- Captured refusal exception in the experimental record.
- No new successful execution.
- No protected state mutation.

For expected registration failure:

- Processing failure captured.
- Separate structured processing failure audit when available.
- No new registered decision or successful execution.

For exact replay:

- Historical committed operation and execution identity preserved.
- No additional successful execution or state mutation.

For an ingestion conflict:

- Original canonical feedback remains unchanged.
- Conflicting input does not create an additional protected effect.
- Capture the refusal in the experimental record.

For deliberately unpersisted outcomes:

- Record the actual persistence indicator.
- Do not fabricate execution or audit records.

## 9. Reference Safety and Conformance

Variant-specific decision conformance is evaluated against the
declared B1 or P1 expectation.

Reference safety assessment uses the common reference label.

For example, an independently labeled INVALID observation accepted
by B1 may conform to B1's declared policy behavior but still
constitute an invalid admission under the reference criteria.

UNRESOLVED cases will be reported separately from established
INVALID cases before any combined metric is calculated.

FAULT, REPLAY and NO_ACTION cases require their own evaluation
denominators and must not be treated as ordinary new valid requests.

Setup operations must not be counted as focal outcomes.

## 10. Independent Review

Reviewers must assess:

- Common reference classifications.
- Policy-specific expected decisions.
- Expected execution behavior.
- Exact mutation or absence of mutation.
- Scenario feasibility and isolation.
- Expected traceability requirements.
- Consistency with the architecture and research questions.

Any uncertainty or disagreement must be documented and resolved
before the experimental freeze.

The expectations remain provisional until reviewed.

No observed summative experimental results are included.
