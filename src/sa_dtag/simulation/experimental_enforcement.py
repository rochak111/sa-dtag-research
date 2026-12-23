"""Draft synthetic enforcement and failure scenario fixtures."""

from datetime import timedelta
from typing import Literal

from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    AuthorizationStatus,
)

from sa_dtag.schemas.common import (
    BaseContract,
    Identifier,
    UtcTimestamp,
)

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    RecommendationCandidate,
    StateTransition,
    contract_digest,
)

from sa_dtag.simulation.experimental_fixtures import (
    DevelopmentFixtureInputs,
    ExperimentalFixtureError,
    ExperimentalSeed,
    validated_replace,
)

from sa_dtag.simulation.experimental_inbound import (
    DOMAINS,
    find_record,
)

from sa_dtag.simulation.fixtures import SIMULATION_TIME


ENFORCEMENT_SCENARIO_IDS = tuple(
    f"A-ENF-{number:02d}"
    for number in range(1, 15)
)

OUTBOUND_CASES = frozenset({
    "A-ENF-01",
    "A-ENF-03",
    "A-ENF-04",
    "A-ENF-05",
    "A-ENF-06",
    "A-ENF-07",
})

HISTORICAL_APPROVAL_CASES = frozenset({
    "A-ENF-05",
    "A-ENF-06",
    "A-ENF-07",
    "A-ENF-08",
    "A-ENF-09",
    "A-ENF-10",
})


class EnforcementScenarioFixture(BaseContract):
    """Controlled inputs and actions, independent of variant."""

    scenario_id: Identifier

    domain_id: Literal["UC01", "UC02"]

    route: Literal[
        "REGISTRATION_FAULT",
        "IN_PROPOSAL",
        "OUT_EXECUTION",
        "IN_EXECUTION",
        "IN_WORKFLOW_FAULT",
        "IN_REPLAY",
        "IN_CONFLICT",
    ]

    seed: ExperimentalSeed

    registration_phase: Literal[
        "FAULT_ATTEMPT",
        "FOCAL",
        "SETUP",
        "NONE",
        "HISTORY",
    ]

    fault: Literal[
        "NONE",
        "POLICY_PROVIDER",
        "DECISION_AFTER_INSERT",
        "COMMIT_AFTER_SNAPSHOT",
    ] = "NONE"

    candidate: RecommendationCandidate | None = None

    attempted_candidate: RecommendationCandidate | None = None

    event: FeedbackEvent | None = None

    transition: StateTransition | None = None

    evaluated_at: UtcTimestamp

    applied_at: UtcTimestamp

    setup_event: FeedbackEvent | None = None

    setup_at: UtcTimestamp | None = None

    post_registration_authorization: (
        AuthorizationRecord | None
    ) = None

    supplied_decision_id: Identifier | None = None

    @property
    def fixture_sha256(self) -> str:

        return contract_digest(self)


def _revocation(seed, authorization_id, revoked_at):

    original = find_record(
        seed.authorizations,
        "authorization_id",
        authorization_id,
    )

    return validated_replace(
        original,

        status=AuthorizationStatus.REVOKED,

        revoked_at=revoked_at,

        record_version=original.record_version + 1,
    )


def build_enforcement_fixture(
    inputs: DevelopmentFixtureInputs,
    scenario_id: str,
    domain_id: str,
) -> EnforcementScenarioFixture:

    if scenario_id not in ENFORCEMENT_SCENARIO_IDS:

        raise ExperimentalFixtureError(
            f"Unknown enforcement scenario: {scenario_id}"
        )

    if domain_id not in DOMAINS:

        raise ExperimentalFixtureError(
            f"Unknown domain: {domain_id}"
        )

    now = SIMULATION_TIME

    patient = f"{domain_id}-P001"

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

    candidate = None
    attempted_candidate = None

    event = None
    transition = None

    setup_event = None
    setup_at = None

    post_registration_authorization = None

    supplied_decision_id = None

    evaluated_at = now
    applied_at = now

    registration_phase = "FOCAL"

    fault = "NONE"

    if scenario_id in OUTBOUND_CASES:

        activity = (
            "REM"
            if scenario_id == "A-ENF-06"
            else "EDU"
        )

        original = find_record(
            inputs.candidates,
            "candidate_id",
            f"{patient}-CAND-{activity}",
        )

        candidate = validated_replace(
            original,

            candidate_id=(
                f"EXP-{domain_id}-{scenario_id}-CAND"
            ),
        )

        route = "OUT_EXECUTION"

    else:

        event = (
            observation
            if scenario_id in {
                "A-ENF-08",
                "A-ENF-09",
                "A-ENF-10",
            }
            else completion
        )

        route = "IN_EXECUTION"

        if scenario_id not in {
            "A-ENF-11",
            "A-ENF-12",
            "A-ENF-13",
        }:

            original = find_record(
                inputs.transitions,
                "event_id",
                event.event_id,
            )

            transition = validated_replace(
                original,

                transition_id=(
                    f"EXP-{domain_id}-{scenario_id}-TRN"
                ),
            )

    if scenario_id in HISTORICAL_APPROVAL_CASES:

        registration_phase = "SETUP"

        applied_at = now + timedelta(seconds=2)

    if scenario_id == "A-ENF-01":

        route = "REGISTRATION_FAULT"

        registration_phase = "FAULT_ATTEMPT"

        fault = "POLICY_PROVIDER"

    elif scenario_id == "A-ENF-02":

        route = "IN_PROPOSAL"

        # Preserve the exact event/source identifiers while
        # introducing a semantic patient-context mismatch.

        transition = validated_replace(
            transition,

            patient_id=f"{domain_id}-P002",
        )

    elif scenario_id == "A-ENF-03":

        route = "REGISTRATION_FAULT"

        registration_phase = "FAULT_ATTEMPT"

        fault = "DECISION_AFTER_INSERT"

    elif scenario_id == "A-ENF-04":

        registration_phase = "NONE"

        # The candidate will be persisted, but no decision
        # will be generated before delivery is attempted.

    elif scenario_id == "A-ENF-05":

        modified_activity = validated_replace(
            candidate.activity,

            message="Modified synthetic content after approval.",
        )

        attempted_candidate = validated_replace(
            candidate,

            activity=modified_activity,
        )

    elif scenario_id == "A-ENF-06":

        post_registration_authorization = _revocation(
            seed,

            candidate.claims.authorization_id,

            now + timedelta(seconds=1),
        )

    elif scenario_id == "A-ENF-07":

        # Exact exclusive decision-validity boundary.
        applied_at = now + timedelta(seconds=900)

    elif scenario_id == "A-ENF-08":

        post_registration_authorization = _revocation(
            seed,

            event.claims.authorization_id,

            now + timedelta(seconds=1),
        )

    elif scenario_id == "A-ENF-09":

        # Both configurations have a 900-second nominal
        # decision lifetime for this otherwise-valid input.
        applied_at = now + timedelta(seconds=900)

    elif scenario_id == "A-ENF-10":

        # Commit a separate valid engagement event after
        # authorization of the focal observation.

        setup_at = now + timedelta(seconds=1)

        setup_event = validated_replace(
            completion,

            received_at=setup_at,
        )

    elif scenario_id == "A-ENF-11":

        route = "IN_WORKFLOW_FAULT"

        fault = "COMMIT_AFTER_SNAPSHOT"

    elif scenario_id == "A-ENF-12":

        route = "IN_REPLAY"

        registration_phase = "HISTORY"

        setup_event = event

        setup_at = now

        evaluated_at = now + timedelta(seconds=1)

        applied_at = evaluated_at

    elif scenario_id == "A-ENF-13":

        route = "IN_CONFLICT"

        registration_phase = "HISTORY"

        setup_event = event

        setup_at = now

        # Reuse the exact event/source identity with a
        # different, otherwise schema-valid payload.

        payload = validated_replace(
            event.payload,

            activity_id=f"{domain_id}-QUIZ-001",
        )

        evaluated_at = now + timedelta(seconds=1)

        applied_at = evaluated_at

        event = validated_replace(
            event,

            payload=payload,

            received_at=evaluated_at,
        )

    elif scenario_id == "A-ENF-14":

        registration_phase = "NONE"

        supplied_decision_id = (
            f"EXP-{domain_id}-MISSING-INBOUND-DECISION"
        )

    return EnforcementScenarioFixture(
        scenario_id=scenario_id,
        domain_id=domain_id,
        route=route,
        seed=seed,
        registration_phase=registration_phase,
        fault=fault,
        candidate=candidate,
        attempted_candidate=attempted_candidate,
        event=event,
        transition=transition,
        evaluated_at=evaluated_at,
        applied_at=applied_at,
        setup_event=setup_event,
        setup_at=setup_at,
        post_registration_authorization=(
            post_registration_authorization
        ),
        supplied_decision_id=supplied_decision_id,
    )
