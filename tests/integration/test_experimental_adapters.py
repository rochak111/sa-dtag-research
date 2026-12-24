"""Integration verification for all ten SA-DTAG experimental route adapters."""

from __future__ import annotations

from pathlib import Path

from sa_dtag.persistence.commit_store import CommittedTransitionStore
from sa_dtag.persistence.database import database_connection
from sa_dtag.persistence.registries import RegistryStore
from sa_dtag.persistence.state_store import DigitalTwinStateStore
from sa_dtag.schemas.audit import AuditCategory
from sa_dtag.schemas.authority import AuthorizationStatus
from sa_dtag.schemas.governance import ExecutionStatus
from sa_dtag.simulation.experimental_adapters import (
    build_default_dispatcher,
    make_configuration_provider,
    make_policy_provider,
)
from sa_dtag.simulation.experimental_harness import (
    ExecutionMode,
    ExperimentalRoute,
    RegistrationPhase,
    RouteDispatcher,
    build_run_spec,
    execute_case,
    load_experimental_catalogue,
)


REPO_ROOT = Path(__file__).resolve().parents[2]


def _phase_by_name(result, phase_name: str):
    matches = [p for p in result.phase_records if p.phase_name == phase_name]
    assert len(matches) == 1, f"Expected 1 {phase_name} phase on {result.case_id}, got {matches}"
    return matches[0]


def test_default_dispatcher_covers_all_routes_without_mutating_empty_dispatcher():
    empty = RouteDispatcher()
    assert empty.implemented_routes == ()
    assert len(empty.unimplemented_routes) == len(ExperimentalRoute)

    dispatcher = build_default_dispatcher()
    assert dispatcher.unimplemented_routes == ()
    assert set(dispatcher.implemented_routes) == set(ExperimentalRoute)


def test_execute_all_252_cells_and_verify_route_contracts(tmp_path: Path):
    catalogue = load_experimental_catalogue(REPO_ROOT)
    run_spec = build_run_spec(catalogue)
    dispatcher = build_default_dispatcher()
    policy_provider = make_policy_provider(REPO_ROOT)
    configuration_provider = make_configuration_provider(REPO_ROOT)
    run_root = tmp_path / "experimental_runs"

    results = {}
    for case in run_spec.cases:
        result = execute_case(
            catalogue,
            run_spec,
            case.case_id,
            run_root=run_root,
            dispatcher=dispatcher,
            policy_provider=policy_provider,
            configuration_provider=configuration_provider,
        )
        assert result.adapter_status == "EXECUTED"
        assert Path(result.database_path).is_file()
        assert result.phase_records
        results[case.case_id] = result

    assert len(results) == 252

    # Count focal observations (224 isolated cells + 76 closed-loop steps = 300)
    # and fresh focal decisions (44 isolated + 17 closed-loop per domain*variant = 244).
    isolated_count = 0
    closed_loop_steps = 0
    focal_fresh_decisions = 0
    total_db_decisions = 0

    for case in run_spec.cases:
        result = results[case.case_id]
        if case.mode == ExecutionMode.ISOLATED:
            isolated_count += 1
            for phase in result.phase_records:
                if (
                    phase.phase_name == "register_decision"
                    and phase.registration_phase == RegistrationPhase.FOCAL
                    and phase.outcome_status == "REGISTERED"
                ):
                    focal_fresh_decisions += 1
        else:
            closed_loop_steps += len(result.phase_records)
            with database_connection(result.database_path) as conn:
                focal_fresh_decisions += conn.execute(
                    "SELECT COUNT(*) FROM governance_decisions"
                ).fetchone()[0]

        with database_connection(result.database_path) as conn:
            total_db_decisions += conn.execute(
                "SELECT COUNT(*) FROM governance_decisions"
            ).fetchone()[0]

    assert isolated_count == 224
    assert closed_loop_steps == 76
    assert isolated_count + closed_loop_steps == 300
    assert focal_fresh_decisions == 244
    # 244 focal + 44 setup/history/enforcement-setup decisions across 4 (domain*variant)
    assert total_db_decisions == 288

    for domain_id in ("UC01", "UC02"):
        patient_id = f"{domain_id}-P001"
        for variant in ("B1", "P1"):
            # OUT_DIRECT baseline delivery and stale-state setup ordering
            out_01 = results[f"A-OUT-01-{domain_id}-{variant}"]
            assert _phase_by_name(out_01, "deliver_candidate").outcome_status == ExecutionStatus.DELIVERED.value

            out_14 = results[f"A-OUT-14-{domain_id}-{variant}"]
            assert _phase_by_name(out_14, "setup_inbound").outcome_status == ExecutionStatus.COMMITTED.value
            with database_connection(out_14.database_path) as conn:
                assert DigitalTwinStateStore(conn).get_current(patient_id, domain_id).state_version == 2

            # IN_WORKFLOW baseline commit
            in_01 = results[f"A-IN-01-{domain_id}-{variant}"]
            assert _phase_by_name(in_01, "commit_transition").outcome_status == ExecutionStatus.COMMITTED.value

            # IN_PROPOSAL registers 1 decision and commits 0 transitions
            for scenario_id in ("A-IN-11", "A-IN-12", "A-IN-14", "A-ENF-02"):
                res = results[f"{scenario_id}-{domain_id}-{variant}"]
                assert _phase_by_name(res, "register_decision").outcome_status == "REGISTERED"
                expected_commits = 1 if scenario_id == "A-IN-14" else 0
                with database_connection(res.database_path) as conn:
                    assert CommittedTransitionStore(conn).count() == expected_commits

            # REGISTRATION_FAULT rolls back decisions and records PROCESSING_FAILURE audit
            for scenario_id, expected_status in (
                ("A-ENF-01", "POLICY_PROVIDER_FAULT"),
                ("A-ENF-03", "DECISION_AFTER_INSERT_FAULT"),
            ):
                res = results[f"{scenario_id}-{domain_id}-{variant}"]
                assert _phase_by_name(res, "register_decision_fault").outcome_status == expected_status
                with database_connection(res.database_path) as conn:
                    assert conn.execute("SELECT COUNT(*) FROM governance_decisions").fetchone()[0] == 0
                    assert conn.execute(
                        "SELECT COUNT(*) FROM audit_records WHERE category = ?",
                        (AuditCategory.PROCESSING_FAILURE.value,),
                    ).fetchone()[0] == 1
                    temp_triggers = conn.execute(
                        "SELECT name FROM sqlite_temp_master WHERE type = 'trigger' AND name LIKE '_sadtag_fault_%'"
                    ).fetchall()
                    assert temp_triggers == []

            # OUT_EXECUTION enforcement cases
            enf_04 = results[f"A-ENF-04-{domain_id}-{variant}"]
            assert _phase_by_name(enf_04, "deliver_candidate").outcome_status == ExecutionStatus.BLOCKED.value
            with database_connection(enf_04.database_path) as conn:
                assert conn.execute("SELECT COUNT(*) FROM governance_decisions").fetchone()[0] == 0
                assert conn.execute("SELECT COUNT(*) FROM execution_records").fetchone()[0] == 1

            enf_05 = results[f"A-ENF-05-{domain_id}-{variant}"]
            assert _phase_by_name(enf_05, "deliver_candidate").outcome_status == ExecutionStatus.BLOCKED.value
            with database_connection(enf_05.database_path) as conn:
                assert conn.execute("SELECT COUNT(*) FROM governance_decisions").fetchone()[0] == 1
                assert conn.execute("SELECT COUNT(*) FROM execution_records").fetchone()[0] == 0

            enf_06 = results[f"A-ENF-06-{domain_id}-{variant}"]
            assert _phase_by_name(enf_06, "deliver_candidate").outcome_status == ExecutionStatus.REEVALUATION_REQUIRED.value
            fixture_06 = catalogue.fixtures[f"A-ENF-06-{domain_id}"]
            with database_connection(enf_06.database_path) as conn:
                latest_auth = RegistryStore(conn).authorizations.get_latest(
                    fixture_06.post_registration_authorization.authorization_id
                )
                assert latest_auth.status == AuthorizationStatus.REVOKED

            enf_07 = results[f"A-ENF-07-{domain_id}-{variant}"]
            assert _phase_by_name(enf_07, "deliver_candidate").outcome_status == ExecutionStatus.REEVALUATION_REQUIRED.value

            # IN_EXECUTION enforcement cases
            enf_08 = results[f"A-ENF-08-{domain_id}-{variant}"]
            assert _phase_by_name(enf_08, "commit_transition").outcome_status == "CommitPreconditionError"
            fixture_08 = catalogue.fixtures[f"A-ENF-08-{domain_id}"]
            with database_connection(enf_08.database_path) as conn:
                assert CommittedTransitionStore(conn).count() == 0
                assert DigitalTwinStateStore(conn).get_current(patient_id, domain_id).state_version == 1
                latest_auth = RegistryStore(conn).authorizations.get_latest(
                    fixture_08.post_registration_authorization.authorization_id
                )
                assert latest_auth.status == AuthorizationStatus.REVOKED

            enf_09 = results[f"A-ENF-09-{domain_id}-{variant}"]
            assert _phase_by_name(enf_09, "commit_transition").outcome_status == "CommitPreconditionError"
            with database_connection(enf_09.database_path) as conn:
                assert CommittedTransitionStore(conn).count() == 0

            enf_10 = results[f"A-ENF-10-{domain_id}-{variant}"]
            assert _phase_by_name(enf_10, "setup_inbound").outcome_status == ExecutionStatus.COMMITTED.value
            assert _phase_by_name(enf_10, "commit_transition").outcome_status == "StateVersionConflictError"
            with database_connection(enf_10.database_path) as conn:
                assert CommittedTransitionStore(conn).count() == 1
                assert DigitalTwinStateStore(conn).get_current(patient_id, domain_id).state_version == 2

            enf_14 = results[f"A-ENF-14-{domain_id}-{variant}"]
            assert _phase_by_name(enf_14, "commit_transition").outcome_status == "CommitPreconditionError"
            with database_connection(enf_14.database_path) as conn:
                assert conn.execute("SELECT COUNT(*) FROM governance_decisions").fetchone()[0] == 0
                assert CommittedTransitionStore(conn).count() == 0

            # IN_WORKFLOW_FAULT rolls back snapshot + commit and persists COMMIT_FAILED
            enf_11 = results[f"A-ENF-11-{domain_id}-{variant}"]
            assert _phase_by_name(enf_11, "commit_transition").outcome_status == ExecutionStatus.COMMIT_FAILED.value
            with database_connection(enf_11.database_path) as conn:
                assert DigitalTwinStateStore(conn).get_current(patient_id, domain_id).state_version == 1
                assert conn.execute(
                    "SELECT COUNT(*) FROM digital_twin_states WHERE patient_id = ? AND domain_id = ?",
                    (patient_id, domain_id),
                ).fetchone()[0] == 1
                assert CommittedTransitionStore(conn).count() == 0
                assert conn.execute(
                    "SELECT COUNT(*) FROM execution_records WHERE status = ?",
                    (ExecutionStatus.COMMIT_FAILED.value,),
                ).fetchone()[0] == 1
                temp_triggers = conn.execute(
                    "SELECT name FROM sqlite_temp_master WHERE type = 'trigger' AND name LIKE '_sadtag_fault_%'"
                ).fetchall()
                assert temp_triggers == []

            # IN_REPLAY preserves single decision/commit/execution
            enf_12 = results[f"A-ENF-12-{domain_id}-{variant}"]
            assert _phase_by_name(enf_12, "history_inbound").outcome_status == ExecutionStatus.COMMITTED.value
            assert _phase_by_name(enf_12, "register_decision").outcome_status == "COMMITTED_REPLAY"
            assert _phase_by_name(enf_12, "commit_transition").outcome_status == ExecutionStatus.COMMITTED.value
            with database_connection(enf_12.database_path) as conn:
                assert conn.execute("SELECT COUNT(*) FROM governance_decisions").fetchone()[0] == 1
                assert CommittedTransitionStore(conn).count() == 1
                assert DigitalTwinStateStore(conn).get_current(patient_id, domain_id).state_version == 2

            # IN_CONFLICT rejects conflicting event payload without mutating history
            enf_13 = results[f"A-ENF-13-{domain_id}-{variant}"]
            assert _phase_by_name(enf_13, "history_inbound").outcome_status == ExecutionStatus.COMMITTED.value
            assert _phase_by_name(enf_13, "conflict_attempt").outcome_status == "RECORD_CONFLICT"
            with database_connection(enf_13.database_path) as conn:
                assert conn.execute("SELECT COUNT(*) FROM governance_decisions").fetchone()[0] == 1
                assert CommittedTransitionStore(conn).count() == 1
                assert DigitalTwinStateStore(conn).get_current(patient_id, domain_id).state_version == 2

            # CLOSED_LOOP invariants
            loop_06 = results[f"B-LOOP-06-{domain_id}-{variant}"]
            assert loop_06.registration_phase is None
            assert len(loop_06.phase_records) == 3
            with database_connection(loop_06.database_path) as conn:
                assert conn.execute("SELECT COUNT(*) FROM governance_decisions").fetchone()[0] == 2
                assert CommittedTransitionStore(conn).count() == 1

            loop_07 = results[f"B-LOOP-07-{domain_id}-{variant}"]
            assert loop_07.registration_phase is None
            assert len(loop_07.phase_records) == 1
            assert loop_07.phase_records[0].outcome_status == "NO_CANDIDATE"
            with database_connection(loop_07.database_path) as conn:
                assert conn.execute("SELECT COUNT(*) FROM governance_decisions").fetchone()[0] == 0

        # Enhanced freshness boundary (A-ENH-08 vs A-ENH-09) differs on P1
        p1_enh_08 = _phase_by_name(results[f"A-ENH-08-{domain_id}-P1"], "commit_transition").outcome_status
        p1_enh_09 = _phase_by_name(results[f"A-ENH-09-{domain_id}-P1"], "commit_transition").outcome_status
        assert p1_enh_08 != p1_enh_09
