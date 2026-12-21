# SA-DTAG Synthetic Development Fixtures

## Dataset Identification

- Dataset ID: SA-DTAG-SYNTHETIC-V1
- Dataset version: v1
- Generator version: v1
- Purpose: Formative development and integration testing
- Simulation reference time: 2026-01-01T12:00:00Z

## Domain Coverage

- UC01: Type 2 Diabetes Engagement Support
- UC02: Home-Based Post-Stroke Rehabilitation Engagement Support

## Data Origin

All records are artificially constructed.

No real patient records, medical measurements, personally
identifiable information, or clinical treatment recommendations
are included.

The synthetic source identities do not represent authenticated
real-world healthcare professionals or medical devices.

## Dataset Composition

| Component | Count |
|---|---:|
| Initial digital twin states | 8 |
| Registered sources | 22 |
| Authorization records | 8 |
| Evidence records | 2 |
| Verification records | 2 |
| Recommendation candidates | 10 |
| Feedback events | 4 |
| Proposed state transitions | 4 |

## Architectural Constraints

- All initial digital twin states use state version 1.
- Initial states do not claim previously executed transitions.
- Engagement and clinical-relevant state remain separate.
- Initial clinical observation collections are empty.
- Feedback events and proposed transitions are unexecuted inputs.
- Evidence, verification, and authorization records are maintained
  independently of caller-supplied claims.
- Active, missing, revoked, and expired authorization conditions
  are represented for development purposes.
- No governance decisions or experimental outcomes are generated.

## Reproducibility

The generator uses a fixed simulation reference time and
deterministic identifiers rather than randomly generated data.

Generated files are recorded in a manifest with SHA-256 checksums.
The manifest also identifies the domain configuration checksums.

## Limitations

The records are architectural test fixtures, not representative
clinical samples.

They must not be used to infer clinical effectiveness, actual
patient engagement improvement, or real-world safety.

Final evaluation scenarios and expected outcomes will be
developed and independently reviewed separately.
