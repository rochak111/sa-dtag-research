"""Formative verification of deterministic closed-loop simulation."""

import json

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pydantic import ValidationError

from sa_dtag.governance.decision_service import (
    DecisionRegistrationStatus,
)

from sa_dtag.governance.policy_loader import load_policy_set

from sa_dtag.persistence.database import connect_database

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.registry_seed import (
    seed_registry_fixtures,
)

from sa_dtag.persistence.state_seed import (
    seed_initial_states,
)

from sa_dtag.persistence.state_store import (
    DigitalTwinStateStore,
)

from sa_dtag.schemas.authority import VerificationStatus

from sa_dtag.schemas.common import (
    InboundDecision,
    OutboundDecision,
)

from sa_dtag.schemas.governance import (
    ExecutionStatus,
    ExperimentalVariant,
)

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    contract_digest,
)

from sa_dtag.simulation.closed_loop import (
    ClosedLoopSimulator,
    InboundSimulationStep,
    OutboundSimulationStep,
    SimulationError,
    SimulationPlan,
)

from sa_dtag.simulation.configuration import (
    load_domain_configuration,
)


ROOT = Path(__file__).resolve().parents[2]

DATASET = ROOT / "datasets/synthetic/generated/v1"

NOW = datetime(
    2026, 1, 1, 12, 0,
    tzinfo=timezone.utc,
)


def policy_provider(variant, domain_id):

    return load_policy_set(ROOT, variant)


def configuration_provider(domain_id):

    return load_domain_configuration(
        ROOT / "configs/domains"
        / f"{domain_id.lower()}.yaml",

        ROOT / "configs/domains/shared_feedback_v1.yaml",
    )


@pytest.fixture(params=["UC01", "UC02"])
def domain_id(request):

    return request.param


@pytest.fixture(params=list(ExperimentalVariant))
def variant(request):

    return request.param


@contextmanager
def seeded_database(path) -> Iterator:

    connection = connect_database(path)

    try:

        initialize_schema(connection)

        seed_registry_fixtures(
            connection,
            ROOT,
            DATASET,
        )

        seed_initial_states(
            connection,
            ROOT,
            DATASET,
        )

        yield connection

    finally:

        connection.close()


def simulator(connection):

    return ClosedLoopSimulator(
        connection,
        policy_provider,
        configuration_provider,
    )


def current_state(
    connection,
    domain_id,
    patient="P001",
):

    return DigitalTwinStateStore(
        connection
    ).get_current(
        f"{domain_id}-{patient}",
        domain_id,
    )


def event_for(domain_id, suffix):

    events = json.loads(
        (DATASET / "feedback_events.json").read_text(
            encoding="utf-8"
        )
    )

    return next(
        FeedbackEvent.model_validate(event)

        for event in events

        if event["event_id"]
        == f"{domain_id}-P001-EVT-{suffix}"
    )


def make_plan(connection, domain_id):

    initial = current_state(
        connection,
        domain_id,
    )

    return SimulationPlan(
        scenario_id=f"FORMATIVE-LOOP-{domain_id}",
        patient_id=f"{domain_id}-P001",
        domain_id=domain_id,
        initial_state_sha256=contract_digest(initial),
        steps=(
            OutboundSimulationStep(
                step_id="STEP-01",
                at=NOW - timedelta(minutes=10),
                source_id=f"{domain_id}-PERSONALIZER",
            ),
            InboundSimulationStep(
                step_id="STEP-02",
                at=NOW,
                event=event_for(
                    domain_id,
                    "COMPLETION",
                ),
            ),
            InboundSimulationStep(
                step_id="STEP-03",
                at=NOW,
                event=event_for(
                    domain_id,
                    "OBS",
                ),
            ),
            OutboundSimulationStep(
                step_id="STEP-04",
                at=NOW + timedelta(minutes=1),
                source_id=f"{domain_id}-PERSONALIZER",
            ),
        ),
    )


def test_nominal_closed_loop(
    tmp_path,
    domain_id,
    variant,
):

    with seeded_database(
        tmp_path / "nominal.sqlite3"
    ) as connection:

        plan = make_plan(
            connection,
            domain_id,
        )

        result = simulator(connection).run(
            plan,
            variant,
        )

        first, completion, observation, subsequent = (
            result.steps
        )

        assert first.candidate.activity.activity_id == (
            f"{domain_id}-EDU-001"
        )

        assert first.decision.outcome == (
            OutboundDecision.APPROVE
        )

        assert first.execution.record.status == (
            ExecutionStatus.DELIVERED
        )

        assert first.state_before == first.state_after

        assert completion.decision.outcome == (
            InboundDecision.AUTHORIZE_UPDATE
        )

        assert completion.execution.record.status == (
            ExecutionStatus.COMMITTED
        )

        assert completion.state_after.state_version == 2

        assert completion.state_after.engagement.engagement_points == 20

        assert completion.state_after.clinical_relevant == (
            result.initial_state.clinical_relevant
        )

        assert observation.execution.record.status == (
            ExecutionStatus.COMMITTED
        )

        assert observation.state_after.state_version == 3

        assert observation.state_after.engagement == (
            completion.state_after.engagement
        )

        assert len(
            observation.state_after.clinical_relevant.observations
        ) == 1

        assert subsequent.candidate.activity.activity_id == (
            f"{domain_id}-QUIZ-001"
        )

        assert subsequent.candidate.expected_state_version == 3

        assert subsequent.execution.record.status == (
            ExecutionStatus.DELIVERED
        )

        assert subsequent.state_before == (
            subsequent.state_after
        )

        assert [
            step.state_after.state_version
            for step in result.steps
        ] == [1, 2, 3, 3]

        for earlier, later in zip(
            result.steps,
            result.steps[1:],
        ):

            assert earlier.state_after == (
                later.state_before
            )

        assert result.final_state == current_state(
            connection,
            domain_id,
        )


def test_deterministic_simulation_reproduction(
    tmp_path,
    domain_id,
    variant,
):

    with seeded_database(
        tmp_path / "first.sqlite3"
    ) as first:

        plan = make_plan(
            first,
            domain_id,
        )

        original = simulator(first).run(
            plan,
            variant,
        )

    with seeded_database(
        tmp_path / "second.sqlite3"
    ) as second:

        repeated = simulator(second).run(
            plan,
            variant,
        )

    assert original == repeated

    assert contract_digest(original) == (
        contract_digest(repeated)
    )


def test_variant_isolation_with_identical_plan(
    tmp_path,
    domain_id,
):

    results = {}

    plan = None

    for variant in ExperimentalVariant:

        with seeded_database(
            tmp_path / f"{variant.value}.sqlite3"
        ) as connection:

            repository = RegistryStore(
                connection
            ).verification

            record = repository.get_latest(
                f"{domain_id}-P001-VER-001"
            )

            repository.append(
                record.model_copy(
                    update={
                        "record_version":
                            record.record_version + 1,

                        "status":
                            VerificationStatus.INVALID,
                    }
                )
            )

            if plan is None:

                plan = make_plan(
                    connection,
                    domain_id,
                )

            results[variant] = simulator(
                connection
            ).run(
                plan,
                variant,
            )

    baseline = results[ExperimentalVariant.B1]

    proposed = results[ExperimentalVariant.P1]

    assert baseline.plan_sha256 == proposed.plan_sha256

    assert baseline.initial_state == proposed.initial_state

    assert baseline.steps[0].candidate == (
        proposed.steps[0].candidate
    )

    assert baseline.steps[1].state_after == (
        proposed.steps[1].state_after
    )

    assert baseline.steps[2].execution.record.status == (
        ExecutionStatus.COMMITTED
    )

    assert proposed.steps[2].decision.outcome == (
        InboundDecision.REJECT
    )

    assert proposed.steps[2].execution.record.status == (
        ExecutionStatus.BLOCKED
    )

    assert proposed.steps[2].state_before == (
        proposed.steps[2].state_after
    )

    assert baseline.final_state.state_version == 3

    assert proposed.final_state.state_version == 2

    assert baseline.final_state.engagement == (
        proposed.final_state.engagement
    )

    assert len(
        baseline.final_state.clinical_relevant.observations
    ) == 1

    assert len(
        proposed.final_state.clinical_relevant.observations
    ) == 0


def test_closed_loop_duplicate_feedback(
    tmp_path,
    domain_id,
    variant,
):

    with seeded_database(
        tmp_path / "replay.sqlite3"
    ) as connection:

        plan = make_plan(
            connection,
            domain_id,
        )

        later = NOW + timedelta(hours=2)

        repeated = event_for(
            domain_id,
            "COMPLETION",
        ).model_copy(
            update={
                "received_at": later,
            }
        )

        replay_step = InboundSimulationStep(
            step_id="STEP-05",
            at=later,
            event=repeated,
        )

        plan = plan.model_copy(
            update={
                "steps": (
                    *plan.steps,
                    replay_step,
                ),
            }
        )

        result = simulator(connection).run(
            plan,
            variant,
        )

        original = result.steps[1]

        replay = result.steps[-1]

        assert replay.registration_status == (
            DecisionRegistrationStatus.COMMITTED_REPLAY
        )

        assert replay.execution.replayed

        assert replay.execution.record == (
            original.execution.record
        )

        assert replay.state_before == replay.state_after

        assert result.final_state.state_version == 3

        assert result.final_state.engagement.engagement_points == 20


def test_disabled_participation(
    tmp_path,
    domain_id,
    variant,
):

    with seeded_database(
        tmp_path / "disabled.sqlite3"
    ) as connection:

        initial = current_state(
            connection,
            domain_id,
            patient="P004",
        )

        plan = SimulationPlan(
            scenario_id=f"DISABLED-{domain_id}",
            patient_id=f"{domain_id}-P004",
            domain_id=domain_id,
            initial_state_sha256=contract_digest(initial),
            steps=(
                OutboundSimulationStep(
                    step_id="STEP-01",
                    at=NOW,
                    source_id=f"{domain_id}-PERSONALIZER",
                ),
            ),
        )

        result = simulator(connection).run(
            plan,
            variant,
        )

        trace = result.steps[0]

        assert trace.candidate is None

        assert trace.decision is None

        assert trace.execution is None

        assert result.initial_state == result.final_state


def test_database_reuse_rejected(
    tmp_path,
    domain_id,
    variant,
):

    with seeded_database(
        tmp_path / "reuse.sqlite3"
    ) as connection:

        plan = make_plan(
            connection,
            domain_id,
        )

        service = simulator(connection)

        first = service.run(
            plan,
            variant,
        )

        with pytest.raises(
            SimulationError,
            match="unused workflow database",
        ):

            service.run(
                plan,
                variant,
            )

        assert current_state(
            connection,
            domain_id,
        ) == first.final_state


def test_initial_snapshot_mismatch(
    tmp_path,
    domain_id,
):

    with seeded_database(
        tmp_path / "mismatch.sqlite3"
    ) as connection:

        plan = make_plan(
            connection,
            domain_id,
        )

        invalid = plan.model_copy(
            update={
                "initial_state_sha256": "f" * 64,
            }
        )

        with pytest.raises(
            SimulationError,
            match="digest mismatch",
        ):

            simulator(connection).run(
                invalid,
                ExperimentalVariant.P1,
            )

        assert connection.execute(
            """
            SELECT COUNT(*)
            FROM governance_decisions
            """
        ).fetchone()[0] == 0


@pytest.mark.parametrize(
    "failure",
    [
        "duplicate_step",
        "chronological_order",
        "wrong_patient",
        "premature_reception",
    ],
)
def test_invalid_simulation_plan(
    tmp_path,
    domain_id,
    failure,
):

    with seeded_database(
        tmp_path / "invalid.sqlite3"
    ) as connection:

        plan = make_plan(
            connection,
            domain_id,
        )

        data = plan.model_dump(mode="json")

        if failure == "duplicate_step":

            data["steps"][1]["step_id"] = (
                data["steps"][0]["step_id"]
            )

        elif failure == "chronological_order":

            data["steps"][0], data["steps"][1] = (
                data["steps"][1],
                data["steps"][0],
            )

        elif failure == "wrong_patient":

            data["steps"][1]["event"]["patient_id"] = (
                f"{domain_id}-P002"
            )

        else:

            data["steps"][1]["event"]["received_at"] = (
                NOW + timedelta(hours=1)
            ).isoformat()

        with pytest.raises(ValidationError):

            SimulationPlan.model_validate(data)
