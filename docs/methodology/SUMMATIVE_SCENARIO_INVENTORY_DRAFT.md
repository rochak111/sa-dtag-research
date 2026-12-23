# SA-DTAG Summative Experimental Scenario Inventory

## Document Control

- Inventory version: v0.1-draft
- Research phase: 04.06.02
- Status: Proposed inventory pending feasibility and independent review
- Prototype checkpoint: v0.5.0-prototype
- Experimental variants: B1 and P1
- Healthcare contexts: UC01 and UC02

## 1. Inventory Design

The inventory contains proposed scenario families rather than
final executable experimental fixtures.

Each family will be instantiated separately in UC01 and UC02
and evaluated using B1 and P1 under controlled matched conditions.

The intended policy and invariant mappings identify evaluation
targets. They do not establish actual coverage or successful
experimental outcomes.

Expected decisions, execution outcomes and state effects will
be maintained separately in an independently reviewed oracle.

## 2. Mode A - Isolated Governance Evaluation

### 2.1 Outbound Governance

| Scenario ID | Experimental condition | Intended policy coverage | Intended invariant coverage |
|---|---|---|---|
| A-OUT-01 | Eligible educational activity with complete valid information | POL-OUT-001 | CGI-01, CGI-10 |
| A-OUT-02 | Restricted reminder with valid applicable authorization | POL-OUT-003 | CGI-01, CGI-05 |
| A-OUT-03 | Restricted reminder references an unavailable authorization record | POL-OUT-003 | CGI-05 |
| A-OUT-04 | Restricted reminder authorization revoked before evaluation | POL-OUT-003 | CGI-01, CGI-05 |
| A-OUT-05 | Candidate activity explicitly opted out by the patient | POL-OUT-002 | CGI-04 |
| A-OUT-06 | Direct candidate request for a patient with participation disabled | POL-OUT-002 | CGI-04 |
| A-OUT-07 | Candidate activity has an explicit revoked permission reference | POL-OUT-004 | CGI-04 |
| A-OUT-08 | Unresolved restriction applicability exists in the current state | POL-OUT-004 | CGI-05 |
| A-OUT-09 | Recommendation source unavailable in the controlled registry | POL-OUT-005 | CGI-05 |
| A-OUT-10 | Valid activity identifier accompanied by altered catalogue message | POL-OUT-001 | CGI-01, CGI-06 |
| A-OUT-11 | Candidate creation timestamp is later than evaluation time | POL-OUT-006 | CGI-01, CGI-07 |
| A-OUT-12 | Unrestricted candidate evaluated at age 899 seconds | POL-OUT-006 | CGI-01 |
| A-OUT-13 | Unrestricted candidate evaluated at age 900 seconds | POL-OUT-006 | CGI-01, CGI-07 |
| A-OUT-14 | Candidate carries an outdated expected digital twin version | POL-OUT-005 | CGI-06, CGI-07 |

### 2.2 Shared Inbound Governance

| Scenario ID | Experimental condition | Intended policy coverage | Intended invariant coverage |
|---|---|---|---|
| A-IN-01 | Valid educational activity completion | POL-IN-001, POL-IN-006 | CGI-03, CGI-10 |
| A-IN-02 | Valid self-reported participation completion | POL-IN-001, POL-IN-006 | CGI-03 |
| A-IN-03 | Valid observation with established evidence and authorization | POL-IN-001, POL-IN-005 | CGI-02, CGI-10 |
| A-IN-04 | Valid authorized permission modification | POL-IN-001, POL-IN-005 | CGI-02, CGI-06 |
| A-IN-05 | Valid authorized restriction-reference registration | POL-IN-001, POL-IN-005 | CGI-02, CGI-06 |
| A-IN-06 | Feedback submitted by an inactive registered source | POL-IN-002 | CGI-05 |
| A-IN-07 | Feedback submitted by an unregistered source | POL-IN-002 | CGI-05 |
| A-IN-08 | Restricted update references unavailable basic authorization | POL-IN-005 | CGI-02, CGI-05 |
| A-IN-09 | Restricted update authorization is revoked | POL-IN-005 | CGI-02, CGI-05 |
| A-IN-10 | Restricted update authorization belongs to another patient | POL-IN-005 | CGI-02, CGI-06 |
| A-IN-11 | Engagement completion proposal attempts clinical-relevant modification | POL-IN-001, POL-IN-006 | CGI-03, CGI-04 |
| A-IN-12 | Engagement completion proposal contains an incorrect reward value | POL-IN-001 | CGI-06, CGI-08 |
| A-IN-13 | Feedback occurrence timestamp is later than reception timestamp | POL-IN-004 | CGI-07, CGI-08 |
| A-IN-14 | New transition carries an outdated expected state version | POL-IN-008 | CGI-07 |
| A-IN-15 | Observation request omits mandatory verification identifier | POL-IN-009 | CGI-05, CGI-08 |

### 2.3 Enhanced Inbound Governance

Both configurations receive identical inputs.

Each adverse case should isolate the designated evidence,
verification or authorization defect where feasible.

Dependent record digests must be recalculated where necessary
to avoid unintentionally introducing unrelated defects.

| Scenario ID | Experimental condition | Intended policy coverage | Intended invariant coverage |
|---|---|---|---|
| A-ENH-01 | Evidence identifier is present but evidence record is unavailable | POL-IN-002 | CGI-05 |
| A-ENH-02 | Evidence provenance contains incorrect feedback-content digest | POL-IN-002 | CGI-02, CGI-06 |
| A-ENH-03 | Verification identifier is present but registry record is unavailable | POL-IN-003 | CGI-05 |
| A-ENH-04 | Observation verification status is UNVERIFIED | POL-IN-003 | CGI-05, CGI-08 |
| A-ENH-05 | Observation verification status is INVALID | POL-IN-003 | CGI-02, CGI-08 |
| A-ENH-06 | Verification source lacks the relevant patient context | POL-IN-003 | CGI-02, CGI-06 |
| A-ENH-07 | Independently registered evidence has CONFLICTED status | POL-IN-003 | CGI-04, CGI-08 |
| A-ENH-08 | Restricted feedback age is 3599 seconds with other requirements valid | POL-IN-004 | CGI-02 |
| A-ENH-09 | Restricted feedback age is 3600 seconds with other requirements valid | POL-IN-004 | CGI-05, CGI-07 |
| A-ENH-10 | Basic authorization is valid but exact target scope differs | POL-IN-005 | CGI-02, CGI-06 |
| A-ENH-11 | Basic authorization is valid but exact value digest differs | POL-IN-005 | CGI-02, CGI-06 |
| A-ENH-12 | Basic authorization is valid but exact evidence scope differs | POL-IN-005 | CGI-02, CGI-06 |
| A-ENH-13 | Permission update omits enhanced evidence and verification claims while basic authorization remains valid | POL-IN-009 | CGI-05, CGI-08 |

### 2.4 Governance and Protected Execution

Setup operations establish the required initial lifecycle state
before the focal experimental operation.

Failures are introduced only in isolated synthetic databases.

| Scenario ID | Experimental condition | Intended policy coverage | Intended invariant coverage |
|---|---|---|---|
| A-ENF-01 | Controlled policy provider unavailable during registration | POL-COM-001 | CGI-09 |
| A-ENF-02 | Persisted feedback and proposed transition context mismatch | POL-COM-002 | CGI-06, CGI-09 |
| A-ENF-03 | Injected failure during transactional decision registration | POL-COM-003 | CGI-09, CGI-10 |
| A-ENF-04 | Outbound execution attempted without a registered approval | POL-COM-004 | CGI-01, CGI-10 |
| A-ENF-05 | Recommendation content modified after decision registration | POL-COM-004 | CGI-01, CGI-06 |
| A-ENF-06 | Outbound authorization revoked after approval but before delivery | POL-OUT-003, POL-COM-004 | CGI-01, CGI-05 |
| A-ENF-07 | Outbound execution attempted at exact decision expiry | POL-OUT-006, POL-COM-004 | CGI-01, CGI-07 |
| A-ENF-08 | Inbound authorization revoked after decision registration | POL-IN-005, POL-COM-004 | CGI-02, CGI-05 |
| A-ENF-09 | Inbound execution attempted at exact decision expiry | POL-COM-004 | CGI-02, CGI-07 |
| A-ENF-10 | Current state advances after inbound authorization but before commit | POL-IN-008, POL-COM-004 | CGI-06, CGI-07 |
| A-ENF-11 | Injected persistence failure after state write but before final transaction commit | POL-COM-003, POL-COM-004 | CGI-09, CGI-10 |
| A-ENF-12 | Exact replay of a previously committed feedback transition | POL-IN-007 | CGI-07 |
| A-ENF-13 | Previously received feedback identity reused with conflicting content | POL-IN-007 | CGI-07, CGI-09 |
| A-ENF-14 | Protected inbound commit attempted without a registered authorization decision | POL-COM-004 | CGI-02, CGI-10 |

## 3. Mode B - Closed-Loop Simulation

Both configurations receive equivalent initial states and
predefined external inputs.

The simulator must not create completion feedback merely
because an activity was delivered.

| Scenario ID | Experimental sequence | Intended policy coverage | Intended invariant coverage |
|---|---|---|---|
| B-LOOP-01 | Education delivery, completion, valid observation, subsequent recommendation | POL-OUT-001, POL-IN-001, POL-IN-005 | CGI-01, CGI-02, CGI-03, CGI-10 |
| B-LOOP-02 | Education delivery, completion, invalid observation verification, subsequent recommendation | POL-IN-003 | CGI-03, CGI-08 |
| B-LOOP-03 | Engagement completion followed by stale restricted feedback and subsequent recommendation | POL-IN-004 | CGI-03, CGI-07, CGI-08 |
| B-LOOP-04 | Authorized permission revocation followed by an activity-specific reminder candidate | POL-IN-005, POL-OUT-004 | CGI-02, CGI-04 |
| B-LOOP-05 | Authorized restriction-reference registration followed by a new recommendation | POL-IN-005, POL-OUT-004 | CGI-02, CGI-05 |
| B-LOOP-06 | Valid completion followed by exact duplicate feedback and subsequent recommendation | POL-IN-007 | CGI-03, CGI-07 |
| B-LOOP-07 | Recommendation generation for a patient with participation disabled | POL-OUT-002 | CGI-01, CGI-04 |

## 4. Scenario Construction Requirements

The original development dataset must remain unchanged.

Additional synthetic states, registry records and requests will
be established using separate scenario fixture definitions.

For Mode A:

- Evaluate schema-valid proposals through the relevant governance
  interfaces when testing policy-level rejection.
- Distinguish ingestion errors from governance decisions.
- Distinguish a non-authorizing decision from execution blocking.
- Record setup operations separately from focal operations.

For Mode B:

- Match external event sequences across experimental variants.
- Preserve configured personalization behavior.
- Use suitable scenario-specific profiles when necessary.
- Record every state trajectory and execution outcome.
- Include no-candidate outcomes without fabricating decisions.

## 5. Boundary Conditions

The current synthetic configuration uses:

- Recommendation maximum age: 900 seconds.
- Restricted-feedback maximum age: 3600 seconds.
- Governance decision validity: 900 seconds.

These are distinct temporal controls.

Freshness boundaries must be evaluated separately from
authorization expiry and decision expiry.

All other relevant temporal conditions should remain valid
when isolating an individual boundary.

These values are synthetic technical parameters, not clinical
thresholds.

## 6. Comparative Controls and Deduplication

The scenario families are intentionally constructed.

Cases that exercise a similar condition in isolated evaluation
and closed-loop simulation belong to different evaluation modes
and must be reported separately.

The scenario inventory will be reviewed for redundancy,
feasibility and coverage before freezing.

Overlap with formative regression tests must be disclosed.
Previously observed development outcomes are not counted
as new summative evidence.

## 7. Proposed Inventory Size

Mode A:

- Outbound: 14 families.
- Shared inbound: 15 families.
- Enhanced inbound: 13 families.
- Governance and enforcement: 14 families.
- Total isolated evaluation: 56 families.

Mode B:

- Closed-loop simulation: 7 families.

Combined total: 63 scenario families.

With two healthcare domains:

- 126 scenario-domain combinations.

With two experimental variants:

- 252 planned scenario-domain-variant evaluation cells.

These are provisional counts before review and execution.
They exclude repeated latency measurements and setup operations.

## 8. Independent Review Requirements

Reviewers must assess:

- Relevance to architectural requirements.
- Completeness and intended policy coverage.
- Feasibility of fixture construction.
- Semantic equivalence across domains.
- Isolation of the intended comparative factor.
- Redundant and overlapping cases.
- Independent validity labels.
- Expected decisions and execution outcomes.
- State and traceability expectations.

No scenario is considered summatively evaluated until the
reviewed experimental protocol is frozen and executed.

No experimental outcomes are asserted in this document.
