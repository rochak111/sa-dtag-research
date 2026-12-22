# SA-DTAG Governance Implementation Baseline

## Document Control

- Architecture: SA-DTAG
- Architecture version: v1.0-rc.1
- Research phase: 04.04.05
- Status: Verified formative governance decision lifecycle
- Research checkpoint: v0.4.0-governance
- Previous checkpoint: v0.3.0-persistence

## 1. Implementation Scope

This checkpoint establishes the executable governance evaluation
and decision-registration components of the SA-DTAG synthetic
proof of concept.

The implementation uses three-valued policy evaluation, controlled
versioned registries, deterministic decision construction and
transactional decision persistence.

## 2. Policy Inventory

| Rule group | B1 | P1 |
|------------|---:|---:|
| Common | 4 | 4 |
| Outbound | 9 | 9 |
| Shared inbound | 9 | 9 |
| Enhanced inbound | 0 | 6 |
| Total executable rules | 22 | 28 |
| Unique executable conditions | 20 | 26 |

The architecture defines 19 logical policies.

B1 and P1 use identical common, outbound and shared inbound
governance implementations. P1 adds six enhanced inbound rules.

## 3. Implemented Governance Components

- Versioned YAML policy configuration and controlled loading.
- Shared three-valued policy evaluator and outcome precedence.
- Independent, evaluation-scoped registry resolution.
- Transaction-scoped governance evaluation context.
- Common and outbound policy conditions.
- Shared and enhanced inbound policy conditions.
- Unified predicate dispatch with variant isolation.
- Complete registry-binding trace verification.
- Bounded decision validity calculation.
- Deterministic immutable decision construction.
- Transactional decision registration.
- Historical committed replay handling.
- Structured processing failure auditing.

## 4. Decision Lifecycle

Governance decisions bind to the exact persisted request,
patient, domain, source, expected state version, proposed
operations, policy-set identity and registry record versions.

Authorizing decision expiration is the earliest applicable
configured decision deadline, authorization expiration and
freshness deadline.

The deterministic decision identifier is derived from canonical
validated decision content, excluding the identifier itself.

Decision registration does not independently execute a
protected operation.

## 5. Failure Handling

Failed registration transactions are rolled back.

The public decision-registration service attempts to persist
a separate structured processing failure audit after rollback.

Raw exception messages are not included in persisted audit details.
The original processing exception is preserved.

If failure auditing itself fails, both errors are made available
to the caller without granting execution authorization.

The caller-owned transaction interface leaves rollback and
subsequent failure auditing to its caller.

A valid controlled evaluation timestamp is required for
deterministic failure auditing. Invalid timestamps are not
replaced with fabricated simulation times.

Identical failure identities are deduplicated rather than
counted as separate processing attempts.

## 6. Formative Verification

The complete automated regression suite contains 748 passing tests.

Verified properties include:

- Policy inventory and B1/P1 isolation.
- Three-valued policy resolution.
- Outbound and shared inbound equivalence.
- Enhanced evidence and verification evaluation.
- Exact authorization scope validation.
- Decision validity and expiration.
- Deterministic decision identity.
- Decision-registration rollback.
- Structured failure-audit persistence.
- Explicit propagation of audit persistence failure.
- Transactional engagement-completion integration.
- Historical replay without additional state modifications.

The deterministic development dataset contains 60 validated records.

Dataset manifest SHA-256:

670cca4298b6b4b3318dd4c23bbfe0ec971197c92554a5cddc889e7b1f9c8415

## 7. Remaining Implementation

- Comprehensive outbound delivery enforcement.
- Complete inbound execution integration across feedback types.
- Knowledge-based personalization.
- Gamification and simulated interaction.
- Closed-loop workflow orchestration.
- Expanded permission and restriction scenarios.
- Independent experimental oracle review.
- Summative experimental freeze and execution.
- Final comparative analysis.

## 8. Research Interpretation

The verified test results represent formative software and
architectural verification, not summative research findings.

The synthetic thresholds and registry authority model do not
establish clinical validity or production deployment readiness.

The decision contract contains a policy-set digest and registry
bindings. Domain configuration integrity must additionally be
maintained by the controlled configuration provider and the
eventual frozen experimental manifest.

The comparative effectiveness of B1 and P1 remains to be
established through independently reviewed summative experiments.
