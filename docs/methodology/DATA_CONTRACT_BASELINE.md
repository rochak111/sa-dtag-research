# SA-DTAG Data Contract Baseline

## 1. Identification

- Research architecture: SA-DTAG
- Architecture version: v1.0-rc.1
- Research phase: 04.02
- Checkpoint: v0.2.0-data-contracts
- Status: Validated formative development baseline
- Dataset identifier: SA-DTAG-SYNTHETIC-V1
- Dataset version: v1

## 2. Implemented Data Contracts

| Module | Responsibility |
|---|---|
| common.py | Shared identifiers, timestamps, enumerations and primitives |
| state.py | Digital twin state and authorized references |
| requests.py | Recommendation candidates, feedback events and proposed transitions |
| authority.py | Source, evidence, verification and authorization records |
| governance.py | Policy, decision, binding and execution records |
| domain.py | Configurable domain and activity definitions |

## 3. Domain Configurations

Two synthetic healthcare engagement domains are supported:

- UC01: Type 2 Diabetes Engagement Support
- UC02: Home-Based Post-Stroke Rehabilitation Engagement Support

Both domains contain five configured engagement activities
and share a common feedback catalogue containing five
feedback definitions.

These configurations are illustrative implementation inputs
and are not clinically validated treatment protocols.

## 4. Synthetic Dataset Baseline

| Dataset Component | Record Count |
|---|---:|
| Initial digital twin states | 8 |
| Registered sources | 22 |
| Authorization records | 8 |
| Evidence records | 2 |
| Verification records | 2 |
| Recommendation candidates | 10 |
| Feedback events | 4 |
| Proposed state transitions | 4 |
| Total | 60 |

Dataset manifest:

datasets/synthetic/generated/v1/manifest.json

Manifest SHA-256:

670cca4298b6b4b3318dd4c23bbfe0ec971197c92554a5cddc889e7b1f9c8415

Fixed simulation reference time:

2026-01-01T12:00:00Z

## 5. Reproducibility

The dataset generation process uses deterministic identifiers,
fixed timestamps, versioned configurations and canonical
record digest procedures.

Reproduction command:

    python scripts/generate_synthetic_dataset.py

Validation command:

    python scripts/validate_synthetic_dataset.py

The dataset manifest records SHA-256 checksums for generated
record files and associated domain configurations.

These checksums support reproducibility and change detection.
They do not establish real-world source authenticity.

## 6. Formative Test Inventory

| Test Category | Test Count |
|---|---:|
| Research environment | 5 |
| Common schemas | 10 |
| Digital twin state schemas | 15 |
| Request and transition schemas | 20 |
| Authority and evidence schemas | 22 |
| Governance schemas | 27 |
| Domain configurations | 18 |
| Synthetic fixture generation | 12 |
| Dataset validation | 16 |
| Total | 145 |

## 7. Validation Coverage

The current development baseline includes:

- Structural schema validation.
- Dataset manifest validation.
- Configuration and dataset checksum verification.
- Identifier uniqueness validation.
- Patient and domain context consistency.
- Source and authority reference validation.
- Evidence-event digest binding.
- Verification-evidence digest binding.
- Authorization scope and value binding.
- Proposed state transition consistency.
- Engagement reward consistency.
- Deterministic dataset reproduction.

Negative validation tests modify temporary dataset copies.
The original synthetic development dataset remains unchanged.

## 8. Architectural Boundaries

Structural data validation is separate from governance
evaluation and execution enforcement.

Missing, expired and revoked authorizations may be represented
as valid test inputs. Their governance outcomes must be
determined by the implemented policy engine.

The current data contracts do not themselves implement
governance decisions, transactional state updates, recommendation
delivery or clinical safety guarantees.

## 9. Research Evaluation Status

The dataset and associated tests constitute formative
development artifacts.

No real patient data is included.

No summative experimental results, clinical effectiveness
findings or patient outcome improvements are claimed.

The final experimental scenarios, independent expected
outcomes, comparison configurations and experimental freeze
remain pending.
