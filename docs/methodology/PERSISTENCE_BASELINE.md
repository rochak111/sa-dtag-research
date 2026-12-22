# SA-DTAG Persistence and Transaction Baseline

## 1. Identification

- Research architecture: SA-DTAG
- Architecture version: v1.0-rc.1
- Research phase: 04.03
- Research checkpoint: v0.3.0-persistence
- Status: Validated formative persistence baseline
- Database schema version: 1
- Database engine: SQLite

## 2. Persistence Configuration

- Filesystem-backed SQLite database
- Write-ahead logging (WAL)
- Foreign key enforcement enabled
- FULL synchronization mode
- Default busy timeout: 5000 milliseconds
- Explicit write transactions using BEGIN IMMEDIATE
- Runtime databases excluded from source control

The schema comprises 14 database tables covering registry
records, state snapshots, requests, decisions, execution
records, committed transitions, audit records and migrations.

## 3. Implemented Components

| Component | Responsibility |
|---|---|
| Database connection foundation | Controlled connection and transaction lifecycle |
| Versioned migrations | Transactional schema initialization and migration history |
| Registry repositories | Independent versioned authority and evidence records |
| Digital twin state store | Historical state snapshots and current-state pointers |
| Request store | Immutable request persistence and replay detection |
| Decision store | Exact request and operation binding |
| Execution store | Non-successful execution record persistence |
| Audit store | Structured execution and processing failure traces |
| Committed transition store | Historical commit integrity and idempotency classification |
| State application | Deterministic construction of proposed next-state snapshots |
| Commit coordinator | Coordinated atomic state and execution persistence |

## 4. Transactional Commit Process

The commit coordinator performs the following operations:

1. Begin a controlled SQLite write transaction.
2. Classify the incoming event and transition for idempotency.
3. Resolve the persisted event, transition and governance decision.
4. Verify the expected current state version.
5. Resolve the current policy configuration.
6. Verify registered authority versions and common authority constraints.
7. Invoke the mandatory governance revalidation provider.
8. Construct the proposed next-state snapshot.
9. Persist the state snapshot and update the current-state pointer.
10. Persist the successful execution record and corresponding audit.
11. Register the committed transition.
12. Verify the resulting persistence relationships.
13. Complete the transaction.

Failures before successful completion result in attempted rollback.

## 5. Idempotency Classifications

The committed-transition repository supports:

- NEW
- EXACT_REPLAY
- TRANSITION_CONFLICT
- EVENT_CONTENT_CONFLICT
- EVENT_ALREADY_COMMITTED

Exact historical replays return the prior execution record
without repeating the previously committed state update.

The NEW classification does not grant authorization.

## 6. Architectural Boundaries

- Request persistence does not imply governance authorization.
- Decision registration does not imply successful execution.
- State transformation does not independently persist state.
- Successful commit and delivery records cannot be independently
  registered through the ordinary execution persistence API.
- Engagement and clinical-relevant state remain separated.
- Historical authority references are preserved independently
  of current registry versions.

## 7. Formative Test Inventory

| Category | Tests |
|---|---:|
| SQLite connection and transaction foundation | 12 |
| Database schema and migrations | 14 |
| Independent registries | 20 |
| Digital twin state persistence | 22 |
| Request persistence | 19 |
| Governance decision persistence | 21 |
| Execution and audit persistence | 20 |
| Committed-transition lookup | 16 |
| Deterministic state operation application | 22 |
| Transactional commit coordinator | 17 |
| Persistence integration tests | 12 |
| Phase 04.03 total | 195 |
| Previous phase tests | 145 |
| Cumulative total | 340 |

All 340 formative tests passed at the checkpoint.

## 8. Integration Verification

Integration testing covered:

- Equivalent initialization of independent databases.
- Completion workflows across both healthcare domains.
- Observation reference workflows across both domains.
- Historical replay after database reconnection.
- Concurrent identical commit requests.
- Concurrent competing state transitions.
- Simulated persistence failure and subsequent retry.
- Isolation of mutable state and registry histories between
  B1 and P1 database environments.

Both concurrency test cases were successfully repeated five
times. These repetitions are not additional distinct test cases.

## 9. Reproducibility

Synthetic dataset:

SA-DTAG-SYNTHETIC-V1

Dataset manifest SHA-256:

670cca4298b6b4b3318dd4c23bbfe0ec971197c92554a5cddc889e7b1f9c8415

Migration source SHA-256:

3b460385dd529625f646e93277222e54a8689110015b56289cd6bd33ed85161a

Integration test source SHA-256:

cd4e82c6ce781313a5eb139cbae36d9477007fe6b20b2a41a352128a173d6fdb

Reproduction commands:

    python -m pip check
    python scripts/validate_synthetic_dataset.py
    python -m pytest -q

## 10. Limitations and Pending Work

The persistence baseline does not constitute a complete
implementation of the proposed safety-aware architecture.

Formative governance and integration tests use controlled,
artificial decision records and revalidation providers.

The actual B1 and P1 policy configurations and governance
evaluation mechanisms remain to be implemented.

Enhanced evidence linkage, verification, freshness, exact
authorization scope and related policy semantics must be
implemented and evaluated through the actual governance engine.

Outbound delivery enforcement and automatic runtime failure
outcome registration remain pending.

The repository-level integrity checks do not establish protection
against unrestricted direct database access. The audit table
does not maintain a separate digest column for every audit record.

The persistence foundation uses synthetic data only. It does
not establish clinical validity, clinical effectiveness,
production security or actual patient safety.

No summative comparative experimental findings are claimed.

Final evaluation scenarios, independent expected outcomes
and the experimental protocol freeze remain pending.
