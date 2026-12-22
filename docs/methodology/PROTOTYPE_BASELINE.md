# SA-DTAG Functional Prototype Baseline

## Document Control

- Architecture: SA-DTAG
- Architecture version: v1.0-rc.1
- Research phase: 04.05
- Status: Verified formative functional prototype
- Research checkpoint: v0.5.0-prototype
- Previous checkpoint: v0.4.0-governance

## 1. Implementation Scope

The functional synthetic proof of concept integrates all seven
architectural layers:

| Layer | Implemented component |
|-------|----------------------|
| L01 | Feedback ingestion and classification |
| L02 | Versioned digital twin state management |
| L03 | Knowledge-based adaptive personalization |
| L04 | Catalogue-based gamification and engagement |
| L05 | Bidirectional safety and policy governance |
| L06 | Simulated interaction and protected delivery |
| L07 | Structured audit and execution traceability |

Supporting implementations include validated schemas,
transactional persistence, controlled synthetic registries,
versioned policy configurations and deterministic simulation.

## 2. Supported Healthcare Contexts

- UC01: Type 2 diabetes engagement support.
- UC02: Home-based post-stroke rehabilitation engagement support.

Both contexts reuse the same architectural implementation.
Domain-specific definitions are supplied through configuration.

The prototype does not generate clinical treatment recommendations.

## 3. Experimental Configurations

The architecture defines 19 logical governance policies.

| Rule group | B1 | P1 |
|------------|---:|---:|
| Common | 4 | 4 |
| Outbound | 9 | 9 |
| Shared inbound | 9 | 9 |
| Enhanced inbound | 0 | 6 |
| Total executable rules | 22 | 28 |

B1 retains shared safety, authorization, state-separation,
transactional execution and traceability controls.

P1 additionally implements evidence provenance, contextual
verification, enhanced freshness and exact authorization-scope
requirements.

## 4. Functional Workflows

### Outbound

Permitted digital twin projection
-> Knowledge-based personalization
-> Candidate generation
-> Governance decision
-> Execution-time revalidation
-> Protected simulated delivery
-> Execution audit.

### Inbound

Feedback ingestion
-> Classification and immutable transition proposal
-> Governance decision
-> Execution-time revalidation
-> Transactional state commit or non-authorizing outcome
-> Execution audit.

### Closed-loop

Predefined external feedback and outbound interaction steps
are processed using a controlled simulation clock.

Each step captures the before-and-after digital twin snapshots,
request, decision and execution context.

Personalization responds to authorized engagement history changes.

## 5. Supported Feedback Types

- ACTIVITY_COMPLETION
- SELF_REPORTED_COMPLETION
- OBSERVATION_REPORTED
- PERMISSION_CHANGE_REQUEST
- RESTRICTION_CHANGE_REQUEST

Engagement feedback is separated from authorized clinical-relevant
state.

Permission and restriction changes remain subject to governed
transactional execution.

## 6. Formative Automated Verification

| Implementation checkpoint | Passing tests |
|---------------------------|--------------:|
| Validated data contracts | 145 |
| Transactional persistence | 340 |
| Governance lifecycle | 748 |
| Protected outbound workflow | 890 |
| Complete inbound workflow | 992 |
| Deterministic closed-loop simulation | 1024 |

All 1024 tests passed at the functional prototype verification stage.

Verified architectural behavior includes:

- Cross-domain personalization and candidate generation.
- Outbound approval and protected delivery.
- Inbound decision registration and execution-time revalidation.
- Duplicate feedback protection and historical replay.
- Engagement and clinical-relevant state separation.
- Permission and restriction workflow integration.
- Transaction rollback and execution failure handling.
- Experimental variant isolation.
- Deterministic simulation reproduction.
- Adaptive activity selection following engagement completion.

## 7. Formative Prototype Demonstration

Execution command:

    python scripts/run_prototype_demo.py

Eight independent simulation runs were verified using separate
SQLite databases.

| Domain | Scenario | Variant | Final version | Points | Observations |
|--------|----------|---------|--------------:|-------:|-------------:|
| UC01 | Nominal | B1 | 3 | 20 | 1 |
| UC01 | Nominal | P1 | 3 | 20 | 1 |
| UC01 | Invalid verification | B1 | 3 | 20 | 1 |
| UC01 | Invalid verification | P1 | 2 | 20 | 0 |
| UC02 | Nominal | B1 | 3 | 20 | 1 |
| UC02 | Nominal | P1 | 3 | 20 | 1 |
| UC02 | Invalid verification | B1 | 3 | 20 | 1 |
| UC02 | Invalid verification | P1 | 2 | 20 | 0 |

All eight runs passed their predefined formative checks.

These outcomes demonstrate the implemented policy distinction,
not comparative clinical effectiveness.

The original pre-checkpoint demonstration evidence was retained
locally under:

    runtime/prototype-demo-wogn7ji_/

Runtime databases and generated traces are excluded from Git.

The pre-checkpoint demonstration ran against the working tree.
A repeat demonstration against the committed prototype is required
before the research checkpoint tag is created.

## 8. Dataset Integrity

Dataset: SA-DTAG-SYNTHETIC-V1

Purpose: FORMATIVE_DEVELOPMENT_FIXTURES

Total validated records: 60.

Dataset manifest SHA-256:

    670cca4298b6b4b3318dd4c23bbfe0ec971197c92554a5cddc889e7b1f9c8415

The controlled development dataset remains unchanged.

Additional integration and demonstration conditions are established
only in isolated synthetic runtime databases.

## 9. Research Limitations

- No real patient data are used.
- Patient behavior is not independently modeled or predicted.
- Feedback sequences are externally predefined.
- Clinical-relevant state contains governed references.
- Policies and thresholds are synthetic research configurations.
- Clinical effectiveness and treatment validity are not established.
- Interaction is simulated rather than a production patient interface.
- The simulator requires caller-managed isolation between runs.
- Empty workflow repositories do not constitute a durable run-history
  marker for scenarios that generate no operational records.
- Formative test outcomes are not independent summative research results.

## 10. Remaining Research Work

- Complete and independently review the experimental scenario inventory.
- Establish independent expected decisions and execution outcomes.
- Finalize metric definitions and denominators.
- Perform experimental pilot verification.
- Freeze experimental configurations and manifests.
- Execute controlled summative B1/P1 experiments.
- Analyze and retain all experimental results.
- Complete the research manuscript and author review.

## 11. Pre-Checkpoint Demonstration Evidence Digest

43f5f7111bf905eecca7c9a1a9e5e2a906011946cb5203339023a1a040c885a9  runtime/prototype-demo-wogn7ji_/summary.json
