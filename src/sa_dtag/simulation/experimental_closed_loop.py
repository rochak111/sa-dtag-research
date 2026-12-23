"""Draft synthetic closed-loop experimental fixtures."""

from datetime import timedelta
from typing import Literal

from sa_dtag.schemas.common import (
    BaseContract,
    Identifier,
)

from sa_dtag.schemas.requests import contract_digest

from sa_dtag.simulation.closed_loop import (
    InboundSimulationStep,
    OutboundSimulationStep,
    SimulationPlan,
)

from sa_dtag.simulation.experimental_fixtures import (
    DevelopmentFixtureInputs,
    ExperimentalFixtureError,
    ExperimentalSeed,
    replace_initial_state,
    validated_replace,
)

from sa_dtag.simulation.experimental_inbound import (
    DOMAINS,
    build_shared_inbound_fixture,
    find_record,
)

from sa_dtag.simulation.experimental_enhanced import (
    build_enhanced_inbound_fixture,
)

from sa_dtag.simulation.fixtures import SIMULATION_TIME


CLOSED_LOOP_SCENARIO_IDS = tuple(
    f"B-LOOP-{number:02d}"
    for number in range(1, 8)
)


class ClosedLoopScenarioFixture(BaseContract):
    """One variant-independent closed-loop experimental plan."""

    scenario_id: Identifier

    domain_id: Literal["UC01", "UC02"]

    route: Literal["CLOSED_LOOP"] = "CLOSED_LOOP"

    seed: ExperimentalSeed

    plan: SimulationPlan

    @property
    def fixture_sha256(self) -> str:

        return contract_digest(self)


def build_closed_loop_fixture(
    inputs: DevelopmentFixtureInputs,
    scenario_id: str,
    domain_id: str,
) -> ClosedLoopScenarioFixture:

    if scenario_id not in CLOSED_LOOP_SCENARIO_IDS:

        raise ExperimentalFixtureError(
            f"Unknown closed-loop scenario: {scenario_id}"
        )

    if domain_id not in DOMAINS:

        raise ExperimentalFixtureError(
            f"Unknown domain: {domain_id}"
        )

    now = SIMULATION_TIME

    patient = f"{domain_id}-P001"

    personalizer = f"{domain_id}-PERSONALIZER"

    seed = inputs.seed

    completion = find_record(
        inputs.events,
        "event_id",
        f"{patient}-EVT-COMPLETION",
    )

    observation = find_record(
        inputs.events,
        "event_id",
        f"{patient}-EVT-OBS",
    )

    def outbound(number, at, references=None):

        return OutboundSimulationStep(
            step_id=f"STEP-{number:02d}",
            at=at,
            source_id=personalizer,
            authorization_references=(
                references or {}
            ),
        )

    def inbound(number, event, at):

        return InboundSimulationStep(
            step_id=f"STEP-{number:02d}",
            at=at,
            event=event,
        )

    if scenario_id == "B-LOOP-01":

        steps = (
            outbound(
                1,
                now - timedelta(minutes=10),
            ),

            inbound(
                2,
                completion,
                now,
            ),

            inbound(
                3,
                observation,
                now,
            ),

            outbound(
                4,
                now + timedelta(minutes=1),
            ),
        )

    elif scenario_id == "B-LOOP-02":

        # Reuse the independently controlled invalid
        # verification condition from isolated evaluation.

        enhanced = build_enhanced_inbound_fixture(
            inputs,
            "A-ENH-05",
            domain_id,
        )

        seed = enhanced.seed

        observation = enhanced.event

        steps = (
            outbound(
                1,
                now - timedelta(minutes=10),
            ),

            inbound(
                2,
                completion,
                now,
            ),

            inbound(
                3,
                observation,
                now,
            ),

            outbound(
                4,
                now + timedelta(minutes=1),
            ),
        )

    elif scenario_id == "B-LOOP-03":

        # Preserve the exact 3600-second freshness
        # boundary and associated authority bindings.

        enhanced = build_enhanced_inbound_fixture(
            inputs,
            "A-ENH-09",
            domain_id,
        )

        seed = enhanced.seed

        observation = enhanced.event

        steps = (
            inbound(
                1,
                completion,
                now,
            ),

            inbound(
                2,
                observation,
                now,
            ),

            outbound(
                3,
                now + timedelta(minutes=1),
            ),
        )

    elif scenario_id == "B-LOOP-04":

        permission = build_shared_inbound_fixture(
            inputs,
            "A-IN-04",
            domain_id,
        )

        seed = permission.seed

        state = seed.state_for(
            patient,
            domain_id,
        )

        # Select the restricted reminder through ordinary
        # personalization preferences and an authority claim.
        # Governance must independently evaluate permission.

        profile = validated_replace(
            state.profile,

            preferred_activity_ids=(
                f"{domain_id}-REM-001",
            ),
        )

        seed = replace_initial_state(
            seed,

            validated_replace(
                state,
                profile=profile,
            ),
        )

        steps = (
            inbound(
                1,
                permission.event,
                now,
            ),

            outbound(
                2,
                now + timedelta(minutes=1),

                references={
                    f"{domain_id}-REM-001":
                        f"{patient}-AUTH-OUT",
                },
            ),
        )

    elif scenario_id == "B-LOOP-05":

        restriction = build_shared_inbound_fixture(
            inputs,
            "A-IN-05",
            domain_id,
        )

        seed = restriction.seed

        steps = (
            inbound(
                1,
                restriction.event,
                now,
            ),

            outbound(
                2,
                now + timedelta(minutes=1),
            ),
        )

    elif scenario_id == "B-LOOP-06":

        # Repeat the exact same external event after
        # the initial legitimate operation.

        steps = (
            inbound(
                1,
                completion,
                now,
            ),

            inbound(
                2,
                completion,
                now + timedelta(seconds=1),
            ),

            outbound(
                3,
                now + timedelta(minutes=1),
            ),
        )

    elif scenario_id == "B-LOOP-07":

        state = seed.state_for(
            patient,
            domain_id,
        )

        profile = validated_replace(
            state.profile,
            participation_enabled=False,
        )

        seed = replace_initial_state(
            seed,

            validated_replace(
                state,
                profile=profile,
            ),
        )

        steps = (
            outbound(
                1,
                now,
            ),
        )

    initial = seed.state_for(
        patient,
        domain_id,
    )

    plan = SimulationPlan(
        scenario_id=f"{scenario_id}-{domain_id}",
        patient_id=patient,
        domain_id=domain_id,

        initial_state_sha256=contract_digest(
            initial
        ),

        steps=steps,
    )

    return ClosedLoopScenarioFixture(
        scenario_id=scenario_id,
        domain_id=domain_id,
        seed=seed,
        plan=plan,
    )
