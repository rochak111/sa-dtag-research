"""Integration tests for the 04.06.06.01 experimental execution harness foundation."""

import json
from pathlib import Path
import shutil

from pydantic import ValidationError
import pytest

from sa_dtag.schemas.governance import ExperimentalVariant
from sa_dtag.simulation.experimental_harness import (
    DRAFT_EXPERIMENTAL_MANIFEST,
    DRAFT_EXPERIMENTAL_MANIFEST_SHA256,
    EXPECTED_FAMILY_COUNTS,
    ExecutionMode,
    ExperimentalCaseSpec,
    ExperimentalHarnessError,
    ExperimentalRoute,
    HarnessRunSpec,
    PhaseEnvelope,
    RegistrationPhase,
    RouteDispatchResult,
    RouteDispatcher,
    RouteNotImplementedError,
    ScenarioFamily,
    build_run_spec,
    cell_database_path,
    execute_case,
    load_experimental_catalogue,
    select_cases,
    validate_case_schedule,
    validate_cell_database_path,
)


REPO_ROOT = Path(__file__).resolve().parents[2]

FORBIDDEN_ORACLE_FIELDS = frozenset({
    "oracle",
    "expected_outcome",
    "expected_decision",
    "expected_status",
    "expected_classification",
    "reference_classification",
    "classification",
    "ground_truth",
    "verdict",
})


@pytest.fixture(scope="module")
def catalogue():
    return load_experimental_catalogue(REPO_ROOT)


def test_catalogue_dispatches_all_five_families_and_counts(catalogue):
    assert catalogue.experimental_manifest_sha256 == DRAFT_EXPERIMENTAL_MANIFEST_SHA256
    assert dict(catalogue.family_counts) == dict(EXPECTED_FAMILY_COUNTS)
    assert len(catalogue.scenario_ids) == 63
    assert len(catalogue.fixtures) == 126
    assert len(catalogue.cases) == 252

    present_routes = {case.route for case in catalogue.cases}
    assert present_routes == set(ExperimentalRoute)

    # Confirm 44 isolated focal registration cases per domain x variant (14+15+13+2).
    isolated_focal_uc01_b1 = select_cases(
        catalogue,
        domain_ids=("UC01",),
        variants=(ExperimentalVariant.B1,),
        modes=(ExecutionMode.ISOLATED,),
        registration_phases=(RegistrationPhase.FOCAL,),
    )
    assert len(isolated_focal_uc01_b1) == 44
    enf_focal = {
        case.scenario_id
        for case in isolated_focal_uc01_b1
        if case.family == ScenarioFamily.A_ENF
    }
    assert enf_focal == {"A-ENF-02", "A-ENF-11"}

    # Confirm 19 closed-loop steps per domain x variant (56 isolated + 19 = 75; x4 = 300).
    closed_uc01_b1 = select_cases(
        catalogue,
        domain_ids=("UC01",),
        variants=(ExperimentalVariant.B1,),
        modes=(ExecutionMode.CLOSED_LOOP,),
    )
    assert sum(len(case.timestamps.step_timestamps) for case in closed_uc01_b1) == 19
    total_focal_observations = sum(
        len(case.timestamps.step_timestamps)
        if case.mode == ExecutionMode.CLOSED_LOOP
        else 1
        for case in catalogue.cases
    )
    assert total_focal_observations == 300


def test_b1_p1_fixture_digest_equivalence_across_all_126_pairs(catalogue):
    for fixture_id, fixture in catalogue.fixtures.items():
        assert "variant" not in type(fixture).model_fields

        b1 = catalogue.cases_by_id[f"{fixture_id}-B1"]
        p1 = catalogue.cases_by_id[f"{fixture_id}-P1"]

        assert b1.fixture_sha256 == p1.fixture_sha256 == fixture.fixture_sha256
        assert b1.seed_sha256 == p1.seed_sha256 == fixture.seed.seed_sha256
        assert b1.plan_sha256 == p1.plan_sha256
        assert b1.route == p1.route
        assert b1.mode == p1.mode
        assert b1.registration_phase == p1.registration_phase
        assert b1.fault == p1.fault
        assert b1.timestamps == p1.timestamps


def test_deterministic_ids_and_order_invariant_selection(catalogue):
    run_a = build_run_spec(catalogue)
    run_b = build_run_spec(catalogue)
    assert run_a.run_id == run_b.run_id
    assert run_a.schedule_sha256 == run_b.schedule_sha256
    assert run_a.run_id == f"RUN-{run_a.schedule_sha256[:16]}"

    subset_forward = select_cases(
        catalogue,
        scenario_ids=("A-OUT-01", "A-ENH-09", "B-LOOP-03"),
        domain_ids=("UC01", "UC02"),
        variants=("B1", "P1"),
    )
    subset_reversed = select_cases(
        catalogue,
        scenario_ids=("B-LOOP-03", "A-ENH-09", "A-OUT-01"),
        domain_ids=("UC02", "UC01"),
        variants=("P1", "B1"),
    )
    assert subset_forward == subset_reversed
    assert len(subset_forward) == 12
    assert build_run_spec(catalogue, subset_forward).run_id == build_run_spec(
        catalogue, subset_reversed
    ).run_id


def test_contracts_exclude_oracle_fields_and_forbid_mutation(catalogue):
    for model_cls in (
        ExperimentalCaseSpec,
        HarnessRunSpec,
        RouteDispatchResult,
        PhaseEnvelope,
    ):
        assert FORBIDDEN_ORACLE_FIELDS.isdisjoint(model_cls.model_fields)

    sample = catalogue.cases[0]
    with pytest.raises(ValidationError):
        sample.case_id = "MUTATED"

    payload = sample.model_dump(mode="python")
    payload["expected_outcome"] = "APPROVE"
    with pytest.raises(ValidationError):
        ExperimentalCaseSpec.model_validate(payload)


def test_subset_filtering_rejects_unknown_and_empty(catalogue):
    with pytest.raises(ExperimentalHarnessError, match="Unknown scenario_id"):
        select_cases(catalogue, scenario_ids=("A-OUT-99",))

    with pytest.raises(ExperimentalHarnessError, match="Unknown domain_id"):
        select_cases(catalogue, domain_ids=("UC99",))

    with pytest.raises(ExperimentalHarnessError, match="Unknown route"):
        select_cases(catalogue, routes=("UNKNOWN_ROUTE",))

    with pytest.raises(ExperimentalHarnessError, match="Unknown family"):
        select_cases(catalogue, families=("Z-BAD",))

    with pytest.raises(ExperimentalHarnessError, match="Unknown variant"):
        select_cases(catalogue, variants=("P2",))

    with pytest.raises(ExperimentalHarnessError, match="matched no experimental cases"):
        select_cases(
            catalogue,
            families=("B-LOOP",),
            routes=("OUT_DIRECT",),
        )

    assert (
        select_cases(
            catalogue,
            families=("B-LOOP",),
            routes=("OUT_DIRECT",),
            allow_empty=True,
        )
        == ()
    )


def test_schedule_validation_rejects_duplicates_missing_and_mismatches(catalogue):
    sample = catalogue.cases[0]
    with pytest.raises(ExperimentalHarnessError, match="Duplicate case_id"):
        validate_case_schedule([sample, sample])

    with pytest.raises(ExperimentalHarnessError, match="Incomplete experimental schedule"):
        validate_case_schedule(
            catalogue.cases[:-1],
            require_complete=True,
            expected_scenario_ids=catalogue.scenario_ids,
        )

    # Drop one entire scenario family.
    missing_family = tuple(
        case for case in catalogue.cases if case.family != ScenarioFamily.B_LOOP
    )
    with pytest.raises(ExperimentalHarnessError, match="28 missing cells"):
        validate_case_schedule(
            missing_family,
            require_complete=True,
            expected_scenario_ids=catalogue.scenario_ids,
        )

    # Corrupt P1 fixture digest inside a B1/P1 pair.
    b1 = catalogue.cases_by_id["A-OUT-01-UC01-B1"]
    p1 = catalogue.cases_by_id["A-OUT-01-UC01-P1"]
    tampered_p1 = ExperimentalCaseSpec.model_validate(
        {**p1.model_dump(mode="python"), "fixture_sha256": "0" * 64}
    )
    with pytest.raises(ExperimentalHarnessError, match="B1/P1 input-contract mismatch"):
        validate_case_schedule([b1, tampered_p1])

    # Unknown route rejected at contract boundary.
    with pytest.raises(ValidationError):
        ExperimentalCaseSpec.model_validate(
            {**b1.model_dump(mode="python"), "route": "INVALID_ROUTE"}
        )


def test_manifest_tampering_and_non_object_json_rejected(tmp_path):
    tampered = tmp_path / "manifest.json"
    shutil.copyfile(REPO_ROOT / DRAFT_EXPERIMENTAL_MANIFEST, tampered)
    data = json.loads(tampered.read_text(encoding="utf-8"))
    data["_tamper_marker"] = True
    tampered.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(ExperimentalHarnessError, match="SHA-256 mismatch"):
        load_experimental_catalogue(REPO_ROOT, manifest_path=tampered)

    array_manifest = tmp_path / "array_manifest.json"
    array_manifest.write_text("[]", encoding="utf-8")
    with pytest.raises(ExperimentalHarnessError, match="SHA-256 mismatch"):
        load_experimental_catalogue(REPO_ROOT, manifest_path=array_manifest)


def test_database_path_safety_rejections(tmp_path):
    run_root = tmp_path / "runs"
    run_root.mkdir()

    existing_file = run_root / "existing.sqlite3"
    existing_file.write_bytes(b"keep-me")
    with pytest.raises(ExperimentalHarnessError, match="existing cell database"):
        validate_cell_database_path(existing_file, allowed_root=run_root)
    assert existing_file.read_bytes() == b"keep-me"

    existing_dir = run_root / "dir.sqlite3"
    existing_dir.mkdir()
    with pytest.raises(ExperimentalHarnessError, match="existing cell database"):
        validate_cell_database_path(existing_dir, allowed_root=run_root)

    sidecar_target = run_root / "stale.sqlite3"
    Path(f"{sidecar_target}-wal").write_bytes(b"wal")
    with pytest.raises(ExperimentalHarnessError, match="sidecar"):
        validate_cell_database_path(sidecar_target, allowed_root=run_root)

    real_target = tmp_path / "outside.sqlite3"
    link_path = run_root / "link.sqlite3"
    link_path.symlink_to(real_target)
    with pytest.raises(ExperimentalHarnessError, match="symlink"):
        validate_cell_database_path(link_path, allowed_root=run_root)

    escaped = run_root / ".." / "escape.sqlite3"
    with pytest.raises(ExperimentalHarnessError, match="escapes run_root"):
        validate_cell_database_path(escaped, allowed_root=run_root)

    with pytest.raises(ExperimentalHarnessError, match="filesystem-backed"):
        validate_cell_database_path(":memory:", allowed_root=run_root)

    with pytest.raises(ExperimentalHarnessError, match=".sqlite3 or .db"):
        validate_cell_database_path(run_root / "bad.json", allowed_root=run_root)


def test_route_dispatch_gating_fresh_db_and_identity_checks(catalogue, tmp_path):
    run_root = tmp_path / "runs"
    case = catalogue.cases_by_id["A-OUT-01-UC01-B1"]
    run_spec = build_run_spec(catalogue, [case])

    empty_dispatcher = RouteDispatcher()
    assert empty_dispatcher.implemented_routes == ()
    assert len(empty_dispatcher.unimplemented_routes) == len(ExperimentalRoute)

    with pytest.raises(RouteNotImplementedError, match="OUT_DIRECT"):
        execute_case(
            catalogue,
            run_spec,
            case.case_id,
            run_root=run_root,
            dispatcher=empty_dispatcher,
        )

    # Unimplemented route must not create any database file.
    expected_db = cell_database_path(run_root, run_spec.run_id, case)
    assert not expected_db.exists()

    def stub_adapter(context):
        mode = context.connection.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode.lower() == "wal"
        return RouteDispatchResult(
            run_id=context.run_id,
            case_id=context.case.case_id,
            scenario_id=context.case.scenario_id,
            domain_id=context.case.domain_id,
            variant=context.case.variant,
            mode=context.case.mode,
            route=context.case.route,
            registration_phase=context.case.registration_phase,
            fixture_sha256=context.case.fixture_sha256,
            seed_sha256=context.case.seed_sha256,
            plan_sha256=context.case.plan_sha256,
            database_path=str(context.database_path),
            phase_records=(
                PhaseEnvelope(
                    phase_name="STUB_DISPATCH",
                    registration_phase=context.case.registration_phase,
                    outcome_status="STUB_OK",
                ),
            ),
        )

    dispatcher = RouteDispatcher()
    dispatcher.register(ExperimentalRoute.OUT_DIRECT, stub_adapter)
    with pytest.raises(ExperimentalHarnessError, match="already registered"):
        dispatcher.register(ExperimentalRoute.OUT_DIRECT, stub_adapter)

    result = execute_case(
        catalogue,
        run_spec,
        case.case_id,
        run_root=run_root,
        dispatcher=dispatcher,
    )
    assert result.case_id == case.case_id
    assert result.adapter_status == "EXECUTED"
    assert expected_db.is_file()

    # Re-executing the same cell onto the same run_root must refuse existing DB.
    with pytest.raises(ExperimentalHarnessError, match="existing cell database"):
        execute_case(
            catalogue,
            run_spec,
            case.case_id,
            run_root=run_root,
            dispatcher=dispatcher,
        )

    # Misattributed adapter result must be rejected.
    def bad_adapter(context):
        good = stub_adapter(context)
        return RouteDispatchResult.model_validate(
            {**good.model_dump(mode="python"), "case_id": "WRONG-CASE-ID"}
        )

    bad_dispatcher = RouteDispatcher({ExperimentalRoute.OUT_DIRECT: bad_adapter})
    with pytest.raises(ExperimentalHarnessError, match="identity mismatch on 'case_id'"):
        execute_case(
            catalogue,
            run_spec,
            case.case_id,
            run_root=tmp_path / "runs_bad",
            dispatcher=bad_dispatcher,
        )
