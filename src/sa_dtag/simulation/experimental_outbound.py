"""Draft synthetic outbound experimental scenario fixtures."""

from datetime import timedelta
from typing import Literal

from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    AuthorizationScope,
    AuthorizationStatus,
    OperationAction,
    transition_value_digest,
)

from sa_dtag.schemas.common import (
    BaseContract,
    Direction,
    Identifier,
    StateCategory,
    UtcTimestamp,
)

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    RecommendationCandidate,
    RestrictionValue,
    StateTarget,
    contract_digest,
)

from sa_dtag.schemas.state import (
    AdmissionOrigin,
    ClinicalRestrictionReference,
    PermissionStatus,
)

from sa_dtag.simulation.experimental_fixtures import (
    DevelopmentFixtureInputs,
    ExperimentalFixtureError,
    ExperimentalSeed,
    replace_initial_state,
    validated_replace,
)

from sa_dtag.simulation.fixtures import SIMULATION_TIME


OUTBOUND_SCENARIO_IDS = tuple(
    f"A-OUT-{number:02d}"
    for number in range(1, 15)
)

DOMAINS = ("UC01", "UC02")

RESTRICTED_SCENARIOS = frozenset({
    "A-OUT-02",
    "A-OUT-03",
    "A-OUT-04",
    "A-OUT-07",
    "A-OUT-08",
})


class OutboundScenarioFixture(BaseContract):
    """Variant-independent experimental input specification."""

    scenario_id: Identifier

    domain_id: Literal["UC01", "UC02"]

    route: Literal["OUT_DIRECT"] = "OUT_DIRECT"

    seed: ExperimentalSeed

    candidate: RecommendationCandidate

    evaluated_at: UtcTimestamp

    delivery_at: UtcTimestamp

    setup_event: FeedbackEvent | None = None

    @property
    def fixture_sha256(self) -> str:

        return contract_digest(self)


def _find_one(records, field, value):

    matches = tuple(
        record
        for record in records
        if getattr(record, field) == value
    )

    if len(matches) != 1:

        raise ExperimentalFixtureError(
            f"Expected one fixture for {field}={value}"
        )

    return matches[0]


def _add_initial_restriction(seed, state, now):

    domain = state.domain_id
    patient = state.patient_id

    restriction_id = f"{patient}-EXP-RESTRICTION"

    authorization_id = f"{patient}-EXP-AUTH-RESTRICTION"

    value = RestrictionValue(
        kind="RESTRICTION_REFERENCE",
        restriction_id=restriction_id,
    )

    authorization = AuthorizationRecord(
        authorization_id=authorization_id,

        issuer_source_id=f"{domain}-AUTHORITY",

        subject_source_id=f"{domain}-AUTHORITY",

        scope=AuthorizationScope(
            direction=Direction.INBOUND,
            patient_id=patient,
            domain_id=domain,
            action=OperationAction.UPSERT,
            target=StateTarget(
                category=StateCategory.CLINICAL_RELEVANT,
                attribute="restrictions",
                resource_id=restriction_id,
            ),
            value_sha256=transition_value_digest(value),
        ),

        status=AuthorizationStatus.ACTIVE,

        issued_at=now - timedelta(days=2),

        valid_from=now - timedelta(days=1),

        expires_at=now + timedelta(days=1),

        record_version=1,
    )

    restriction = ClinicalRestrictionReference(
        restriction_id=restriction_id,
        authorization_id=authorization_id,
        origin=AdmissionOrigin.INITIAL_FIXTURE,
    )

    clinical = validated_replace(
        state.clinical_relevant,

        restrictions=(
            *state.clinical_relevant.restrictions,
            restriction,
        ),
    )

    revised_state = validated_replace(
        state,
        clinical_relevant=clinical,
    )

    seed = validated_replace(
        seed,

        authorizations=(
            *seed.authorizations,
            authorization,
        ),
    )

    return replace_initial_state(
        seed,
        revised_state,
    )


def build_outbound_fixture(
    inputs: DevelopmentFixtureInputs,
    scenario_id: str,
    domain_id: str,
) -> OutboundScenarioFixture:

    if scenario_id not in OUTBOUND_SCENARIO_IDS:

        raise ExperimentalFixtureError(
            f"Unknown outbound scenario: {scenario_id}"
        )

    if domain_id not in DOMAINS:

        raise ExperimentalFixtureError(
            f"Unknown domain: {domain_id}"
        )

    now = SIMULATION_TIME

    patient_id = f"{domain_id}-P001"

    seed = inputs.seed

    state = seed.state_for(
        patient_id,
        domain_id,
    )

    activity = (
        "REM"
        if scenario_id in RESTRICTED_SCENARIOS
        else "EDU"
    )

    baseline_candidate = _find_one(
        inputs.candidates,
        "candidate_id",
        f"{patient_id}-CAND-{activity}",
    )

    candidate = validated_replace(
        baseline_candidate,
        candidate_id=f"EXP-{domain_id}-{scenario_id}-CAND",
    )

    evaluated_at = now

    setup_event = None

    if scenario_id == "A-OUT-03":

        claims = validated_replace(
            candidate.claims,
            authorization_id=f"{patient_id}-UNKNOWN-AUTH",
        )

        candidate = validated_replace(
            candidate,
            claims=claims,
        )

    elif scenario_id == "A-OUT-04":

        authorization = _find_one(
            seed.authorizations,
            "authorization_id",
            candidate.claims.authorization_id,
        )

        revised = validated_replace(
            authorization,

            record_version=authorization.record_version + 1,

            status=AuthorizationStatus.REVOKED,

            revoked_at=now - timedelta(seconds=30),
        )

        seed = validated_replace(
            seed,

            authorizations=(
                *seed.authorizations,
                revised,
            ),
        )

    elif scenario_id == "A-OUT-05":

        activity_id = candidate.activity.activity_id

        profile = validated_replace(
            state.profile,

            preferred_activity_ids=tuple(
                item
                for item in state.profile.preferred_activity_ids
                if item != activity_id
            ),

            opted_out_activity_ids=(
                *state.profile.opted_out_activity_ids,
                activity_id,
            ),
        )

        seed = replace_initial_state(
            seed,

            validated_replace(
                state,
                profile=profile,
            ),
        )

    elif scenario_id == "A-OUT-06":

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

    elif scenario_id == "A-OUT-07":

        permissions = tuple(
            validated_replace(
                permission,
                status=PermissionStatus.REVOKED,
            )

            if permission.activity_id
            == candidate.activity.activity_id

            else permission

            for permission
            in state.clinical_relevant.permissions
        )

        clinical = validated_replace(
            state.clinical_relevant,
            permissions=permissions,
        )

        seed = replace_initial_state(
            seed,

            validated_replace(
                state,
                clinical_relevant=clinical,
            ),
        )

    elif scenario_id == "A-OUT-08":

        seed = _add_initial_restriction(
            seed,
            state,
            now,
        )

    elif scenario_id == "A-OUT-09":

        candidate = validated_replace(
            candidate,
            source_id=f"{domain_id}-UNKNOWN-PERSONALIZER",
        )

    elif scenario_id == "A-OUT-10":

        activity_payload = validated_replace(
            candidate.activity,
            message="Unconfigured synthetic activity content.",
        )

        candidate = validated_replace(
            candidate,
            activity=activity_payload,
        )

    elif scenario_id == "A-OUT-11":

        candidate = validated_replace(
            candidate,
            created_at=now + timedelta(seconds=1),
        )

    elif scenario_id == "A-OUT-12":

        candidate = validated_replace(
            candidate,
            created_at=now - timedelta(seconds=899),
        )

    elif scenario_id == "A-OUT-13":

        candidate = validated_replace(
            candidate,
            created_at=now - timedelta(seconds=900),
        )

    elif scenario_id == "A-OUT-14":

        # The harness must execute this legitimate setup
        # event before evaluating the old candidate.
        # No version-2 state is fabricated.

        setup_event = _find_one(
            inputs.events,
            "event_id",
            f"{patient_id}-EVT-COMPLETION",
        )

        candidate = validated_replace(
            candidate,
            created_at=now - timedelta(seconds=1),
        )

        evaluated_at = now + timedelta(seconds=1)

    return OutboundScenarioFixture(
        scenario_id=scenario_id,
        domain_id=domain_id,
        seed=seed,
        candidate=candidate,
        evaluated_at=evaluated_at,
        delivery_at=evaluated_at,
        setup_event=setup_event,
    )
