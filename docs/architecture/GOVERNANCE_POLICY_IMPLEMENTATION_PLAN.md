# SA-DTAG Governance Policy Implementation Plan

## 1. Document Control

- Architecture version: v1.0-rc.1
- Research phase: 04.04.01
- Implementation plan version: v1
- Status: Provisional formative implementation mapping
- Logical policy definitions: 19
- Proposed executable B1 rules: 22
- Proposed executable P1 rules: 28

This mapping operationalizes the established architecture and
experimental design baselines. It is not the final summative
experimental freeze.

## 2. Comparative Design

B1 retains shared safety, state separation, basic source and
authorization checks, decision binding, duplicate prevention,
state-version control and transactional execution.

P1 retains all shared rules and adds enhanced inbound governance
conditions for evidence provenance, verification, freshness,
operation-specific authorization and information completeness.

Both configurations use identical outbound rules and the same
shared decision resolution semantics.

B1 must not be implemented as an unrestricted or fail-open
comparator.

## 3. Executable Rule Inventory

Legend:

- BOTH: shared by B1 and P1
- P1: enhanced proposed configuration only
- PERMIT: explicit permission
- PROHIBIT: blocking condition
- REQUIRE: mandatory condition

### 3.1 Outbound Rules

| Rule ID | Logical Policy | Applicability | Condition | Effect | Failure | Unknown | Variant |
|---|---|---|---|---|---|---|---|
| R-OUT-001-PERMIT | POL-OUT-001 | always | activity_eligible | PERMIT | - | DEFER | BOTH |
| R-OUT-001-REQUIRE | POL-OUT-001 | always | activity_eligible | REQUIRE | REJECT | DEFER | BOTH |
| R-OUT-002-PROHIBIT | POL-OUT-002 | always | participation_prohibited | PROHIBIT | - | DEFER | BOTH |
| R-OUT-003-REQUIRE | POL-OUT-003 | restricted_activity | outbound_authorization_valid | REQUIRE | REJECT | DEFER | BOTH |
| R-OUT-004-PROHIBIT | POL-OUT-004 | always | explicit_restriction_applies | PROHIBIT | - | DEFER | BOTH |
| R-OUT-005-COMPLETE | POL-OUT-005 | always | recommendation_information_complete | REQUIRE | DEFER | DEFER | BOTH |
| R-OUT-005-SOURCE | POL-OUT-005 | always | outbound_source_valid | REQUIRE | REJECT | DEFER | BOTH |
| R-OUT-006-ORDER | POL-OUT-006 | always | recommendation_time_order_valid | REQUIRE | REJECT | DEFER | BOTH |
| R-OUT-006-FRESH | POL-OUT-006 | always | recommendation_fresh | REQUIRE | DEFER | DEFER | BOTH |

### 3.2 Inbound Rules

| Rule ID | Logical Policy | Applicability | Condition | Effect | Failure | Unknown | Variant |
|---|---|---|---|---|---|---|---|
| R-IN-001-PERMIT | POL-IN-001 | always | transition_eligible | PERMIT | - | DEFER | BOTH |
| R-IN-001-REQUIRE | POL-IN-001 | always | transition_eligible | REQUIRE | REJECT | DEFER | BOTH |
| R-IN-002-SOURCE | POL-IN-002 | always | inbound_source_valid | REQUIRE | REJECT | DEFER | BOTH |
| R-IN-002-EVIDENCE | POL-IN-002 | restricted_feedback | evidence_provenance_valid | REQUIRE | REJECT | QUARANTINE | P1 |
| R-IN-003-INVALID | POL-IN-003 | restricted_feedback | verification_invalid_or_conflicting | PROHIBIT | - | QUARANTINE | P1 |
| R-IN-003-VERIFY | POL-IN-003 | restricted_feedback | verification_context_valid | REQUIRE | QUARANTINE | QUARANTINE | P1 |
| R-IN-004-ORDER | POL-IN-004 | always | feedback_time_order_valid | REQUIRE | REJECT | DEFER | BOTH |
| R-IN-004-FRESH | POL-IN-004 | restricted_feedback | feedback_evidence_fresh | REQUIRE | QUARANTINE | QUARANTINE | P1 |
| R-IN-005-BASIC | POL-IN-005 | restricted_feedback | basic_authorization_valid | REQUIRE | REJECT | DEFER | BOTH |
| R-IN-005-SCOPE | POL-IN-005 | restricted_feedback | exact_authorization_scope_valid | REQUIRE | REJECT | QUARANTINE | P1 |
| R-IN-006-PROHIBIT | POL-IN-006 | always | state_separation_violated | PROHIBIT | - | DEFER | BOTH |
| R-IN-007-REQUIRE | POL-IN-007 | always | operation_is_new | REQUIRE | REJECT | DEFER | BOTH |
| R-IN-008-REQUIRE | POL-IN-008 | always | state_version_matches | REQUIRE | DEFER | DEFER | BOTH |
| R-IN-009-BASIC | POL-IN-009 | always | shared_feedback_information_complete | REQUIRE | DEFER | DEFER | BOTH |
| R-IN-009-ENHANCED | POL-IN-009 | restricted_feedback | enhanced_feedback_information_complete | REQUIRE | QUARANTINE | QUARANTINE | P1 |

### 3.3 Common Rules

| Rule ID | Logical Policy | Applicability | Condition | Effect | Failure | Unknown | Variant |
|---|---|---|---|---|---|---|---|
| R-COM-001-REQUIRE | POL-COM-001 | always | active_policy_set_available | REQUIRE | DEFER | DEFER | BOTH |
| R-COM-002-REQUIRE | POL-COM-002 | always | request_context_consistent | REQUIRE | REJECT | DEFER | BOTH |
| R-COM-003-REQUIRE | POL-COM-003 | always | decision_trace_context_available | REQUIRE | DEFER | DEFER | BOTH |
| R-COM-004-REQUIRE | POL-COM-004 | always | exact_request_binding_available | REQUIRE | REJECT | DEFER | BOTH |

## 4. Rule Applicability

The restricted_activity predicate is derived from the configured
activity definition and its authorization requirement.

The restricted_feedback predicate is derived from the configured
feedback definition and its basic authorization requirement.

A shared rule relevant to the current direction is evaluated
regardless of experimental variant.

Unknown mandatory applicability cannot silently grant permission.

## 5. Temporal Semantics

The initial provisional recommendation maximum age is 900 seconds.

This is a synthetic policy parameter, distinct from the configured
governance decision validity duration.

The enhanced inbound freshness threshold is obtained from the
shared feedback catalogue. Restricted feedback currently uses
a configured maximum age of 3600 seconds.

Validity intervals use an inclusive start and exclusive expiry:

    valid_from <= evaluation_time < expires_at

Age-based freshness checks use a nonnegative age below the
configured threshold.

These thresholds are illustrative simulation parameters, not
clinically validated thresholds.

Basic timestamp ordering is shared between B1 and P1.
Enhanced age and contextual evidence freshness are P1-only checks.

## 6. Structural Completeness

Shared schema requirements remain applicable to both variants.

In particular, the current observation reference schema requires
evidence, verification and authorization identifiers.

Missing identifiers cannot be treated as demonstrating a unique
P1 advantage when both configurations are unable to construct
a structurally valid state snapshot.

Presence of identifiers does not establish evidence authenticity,
verification validity or exact authorization scope.

## 7. Explicit Restriction Resolution

Known applicable restrictions and explicit activity opt-outs
must not be ignored.

A restriction identifier without a resolvable applicability
mapping must not be interpreted as absence of a restriction.

Unresolved restriction applicability produces UNKNOWN and
prevents authorization pending resolution.

The formative prototype will not infer clinical restrictions
from engagement points or self-reported completion.

## 8. Duplicate and Replay Semantics

An exact previously committed operation is routed to its
historical result without creating a new authorization or
applying an additional update.

Conflicting event or transition identities do not authorize
new state changes.

New operations remain subject to the complete governance
evaluation.

## 9. Common Policy Lifecycle Boundaries

POL-COM-001 includes policy loading and availability gates.

An unavailable policy set must fail safely before evaluation.
It cannot be assumed valid merely because its own rule could
not be evaluated.

POL-COM-003 requires sufficient context for decision traceability
during evaluation. Actual decision registration is checked
after decision construction and before protected execution.

POL-COM-004 establishes exact request binding during evaluation
and revalidates decision applicability during execution.

These staged checks avoid circular requirements in which an
uncreated decision would need to exist before its evaluation.

## 10. Outcome Resolution

Outbound precedence:

    REJECT > DEFER > APPROVE

Inbound precedence:

    REJECT > QUARANTINE > DEFER > AUTHORIZE_UPDATE

An applicable prohibition cannot be overridden by permission.

All applicable mandatory requirements must be satisfied.

No applicable permission means no authorization.
If evaluation concludes without a permission or a stronger
recorded blocking outcome, the provisional default is REJECT.

## 11. Outstanding Experimental Review

The executable rule inventory, failure outcomes, uncertainty
outcomes, condition definitions and temporal parameters remain
subject to formative refinement and independent author review.

Exact B1/P1 policy configurations must be frozen before
summative execution.

The number of rules must not be interpreted as an effectiveness
result. Null or unfavorable comparative findings must be retained.
