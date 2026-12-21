# SA-DTAG Architecture Baseline

## Document Control

- Architecture: SA-DTAG
- Architecture version: v1.0-rc.1
- Status: Conditional technical freeze
- Research phase: 04.01.05
- Implementation status: Pending

## 1. Architectural Objective

To implement a configurable architecture for digital twin-informed
adaptive gamification with independent bidirectional policy governance.

## 2. Logical Architecture

| ID | Layer | Implementation Module |
|----|-------|-----------------------|
| L01 | Data acquisition and integration | ingestion |
| L02 | Digital twin and state management | digital_twin |
| L03 | Adaptive personalization | personalization |
| L04 | Gamification and engagement | gamification |
| L05 | Bidirectional safety and policy governance | governance |
| L06 | Patient and healthcare professional interaction | interaction |
| L07 | Audit, monitoring and traceability | audit |

Supporting modules:

- schemas
- persistence
- simulation

## 3. Digital Twin State Model

The abstract patient state comprises:

- Profile state (P).
- Engagement state (E).
- Authorized clinical-relevant state (C).
- State version (v).

Raw self-reported and quarantined information must remain separate
from authorized clinical-relevant state.

Engagement achievements must not independently establish verified
clinical improvement.

## 4. Personalization Model

The initial prototype uses knowledge-based personalization.

Candidate engagement activities are generated from permitted patient
context, preferences and configured activity definitions.

Personalization produces candidate recommendations only.

The personalization component does not possess independent authority
to approve recommendations or modify protected state.

## 5. Outbound Governance

Flow:

Permitted state view
-> Personalization
-> Engagement candidate
-> Outbound governance
-> Delivery enforcement
-> Simulated interaction

Decision outcomes:

- APPROVE
- DEFER
- REJECT

Decision precedence:

REJECT > DEFER > APPROVE

An approved recommendation remains subject to execution-time
validation before simulated delivery.

## 6. Inbound Governance

Flow:

Feedback event
-> Ingestion and classification
-> Proposed state transition
-> Inbound governance
-> State-transition enforcement
-> Authorized state commit

Decision outcomes:

- AUTHORIZE_UPDATE
- QUARANTINE
- DEFER
- REJECT

Decision precedence:

REJECT > QUARANTINE > DEFER > AUTHORIZE_UPDATE

Rejected, deferred and quarantined transitions must not modify
the requested authorized state.

## 7. Policy Evaluation Model

Condition evaluation:

- TRUE
- FALSE
- UNKNOWN

Policy effects:

- PERMIT
- PROHIBIT
- REQUIRE

An operation requires an explicit applicable permission and
satisfaction of all relevant mandatory requirements.

Absence of a prohibition is not equivalent to authorization.

Unresolved mandatory conditions must not silently grant permission.

## 8. Logical Governance Policy Catalogue

Outbound policies:

- POL-OUT-001: Activity eligibility.
- POL-OUT-002: Participation preferences.
- POL-OUT-003: Required authorization.
- POL-OUT-004: Explicit restrictions.
- POL-OUT-005: Information completeness.
- POL-OUT-006: Recommendation validity.

Inbound policies:

- POL-IN-001: State-transition eligibility.
- POL-IN-002: Source provenance.
- POL-IN-003: Verification status.
- POL-IN-004: Feedback freshness.
- POL-IN-005: State-update authorization.
- POL-IN-006: State separation.
- POL-IN-007: Duplicate event prevention.
- POL-IN-008: State-version consistency.
- POL-IN-009: Feedback completeness.

Common policies:

- POL-COM-001: Policy availability.
- POL-COM-002: Context consistency.
- POL-COM-003: Decision traceability.
- POL-COM-004: Decision applicability.

Total logical policy definitions: 19.

Executable policy conditions and variant-specific coverage remain
subject to explicit configuration and experimental freeze.

## 9. Governance Algorithms

- ALG-01: Shared governance policy evaluation.
- ALG-02: Outbound recommendation governance.
- ALG-03: Inbound feedback and state-transition governance.
- ALG-04: Recommendation delivery enforcement.
- ALG-05: State-transition enforcement.

## 10. Canonical Governance Invariants

CGI-01: Recommendation delivery requires valid applicable approval.

CGI-02: Restricted state modification requires applicable authorization.

CGI-03: Engagement information cannot independently establish clinical
improvement or modify clinical restrictions.

CGI-04: An applicable prohibition cannot be overridden by permission alone.

CGI-05: Missing mandatory authorization or unresolved requirements
cannot authorize protected execution.

CGI-06: Decisions must bind to the exact patient and permitted operation.

CGI-07: Duplicate, outdated or conflicting operations must not cause
unintended state modification.

CGI-08: Rejected, deferred and quarantined transitions must not modify
the requested authorized state.

CGI-09: Governance and persistence failures must not silently permit
protected execution.

CGI-10: Successful protected operations require corresponding
governance and execution records.

## 11. Execution Enforcement

Policy evaluation and actual execution must remain separate.

Execution must validate:

- Registered decision identity.
- Patient identity.
- Exact operation and target.
- Authorized value or evidence reference.
- Applicable policy version.
- Current authorization validity.
- Relevant state version.
- Previous execution history.

Protected state modifications must be transactional.

Duplicate committed transitions must return the previously recorded
outcome without applying an additional modification.

Failed or outdated operations must not silently modify protected state.

## 12. Data and Authority Boundaries

Source identity, verification evidence and authorization information
must be established through controlled synthetic registries.

A feedback payload cannot independently establish its own authority
or verification status.

The issuing authority and the subject permitted to act must remain
distinguishable.

The prototype does not implement or claim production-grade identity
verification, clinical credentialing or clinically validated policies.

## 13. Change Management

Formative implementation may identify necessary design corrections.

All material changes must be documented before the summative
experimental freeze.

After the summative freeze, changes must not be silently introduced
into reported experimental results.
