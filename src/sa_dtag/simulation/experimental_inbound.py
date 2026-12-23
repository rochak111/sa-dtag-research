"""Draft synthetic shared inbound experimental fixtures."""

from datetime import timedelta
from typing import Literal

from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    AuthorizationScope,
    AuthorizationStatus,
    EvidenceKind,
    EvidenceRecord,
    EvidenceStatus,
    OperationAction,
    SourceStatus,
    VerificationRecord,
    VerificationStatus,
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
    ActivityFeedbackPayload,
    EvidenceClaims,
    FeedbackEvent,
    PermissionFeedbackPayload,
    PermissionValue,
    RestrictionFeedbackPayload,
    RestrictionValue,
    StateTarget,
    StateTransition,
    contract_digest,
    feedback_content_digest,
)

from sa_dtag.schemas.state import PermissionStatus

from sa_dtag.simulation.experimental_fixtures import (
    DevelopmentFixtureInputs,
    ExperimentalFixtureError,
    ExperimentalSeed,
    validated_replace,
)

from sa_dtag.simulation.fixtures import SIMULATION_TIME


SHARED_INBOUND_SCENARIO_IDS = tuple(
    f"A-IN-{number:02d}"
    for number in range(1, 16)
)

DOMAINS = ("UC01", "UC02")

DIRECT_PROPOSAL_SCENARIOS = frozenset({
    "A-IN-11",
    "A-IN-12",
    "A-IN-14",
})


class InboundScenarioFixture(BaseContract):
    """Variant-independent inbound experimental input."""

    scenario_id: Identifier

    domain_id: Literal["UC01", "UC02"]

    route: Literal["IN_WORKFLOW", "IN_PROPOSAL"]

    seed: ExperimentalSeed

    event: FeedbackEvent

    transition: StateTransition | None = None

    evaluated_at: UtcTimestamp

    applied_at: UtcTimestamp

    setup_event: FeedbackEvent | None = None

    @property
    def fixture_sha256(self) -> str:

        return contract_digest(self)


def find_record(records, field, identifier):

    matches = tuple(
        record
        for record in records
        if getattr(record, field) == identifier
    )

    if len(matches) != 1:

        raise ExperimentalFixtureError(
            f"Expected one record for {field}={identifier}"
        )

    return matches[0]


def make_self_reported_event(
    inputs: DevelopmentFixtureInputs,
    domain_id: str,
    suffix="SELF-REPORTED",
) -> FeedbackEvent:

    patient = f"{domain_id}-P001"

    original = find_record(
        inputs.events,
        "event_id",
        f"{patient}-EVT-COMPLETION",
    )

    return validated_replace(
        original,

        event_id=f"{patient}-EVT-{suffix}",

        payload=ActivityFeedbackPayload(
            kind="SELF_REPORTED_COMPLETION",
            activity_id=f"{domain_id}-REF-001",
        ),
    )


def make_restricted_feedback(
    seed: ExperimentalSeed,
    domain_id: str,
    kind: Literal["PERMISSION", "RESTRICTION"],
):
    """Construct independently established synthetic authority records."""

    now = SIMULATION_TIME

    patient = f"{domain_id}-P001"

    source = f"{domain_id}-AUTHORITY"

    prefix = f"{patient}-EXP-{kind}"

    if kind == "PERMISSION":

        resource_id = f"{patient}-PERM-001"

        activity_id = f"{domain_id}-REM-001"

        attribute = "permissions"

        payload = PermissionFeedbackPayload(
            kind="PERMISSION_CHANGE_REQUEST",
            permission_id=resource_id,
            activity_id=activity_id,
            requested_status=PermissionStatus.REVOKED,
        )

        value = PermissionValue(
            kind="PERMISSION_REFERENCE",
            permission_id=resource_id,
            activity_id=activity_id,
            status=PermissionStatus.REVOKED,
        )

        evidence_kind = EvidenceKind.PERMISSION_REFERENCE

    elif kind == "RESTRICTION":

        resource_id = f"{patient}-EXP-RESTRICTION-001"

        attribute = "restrictions"

        payload = RestrictionFeedbackPayload(
            kind="RESTRICTION_CHANGE_REQUEST",
            restriction_id=resource_id,
        )

        value = RestrictionValue(
            kind="RESTRICTION_REFERENCE",
            restriction_id=resource_id,
        )

        evidence_kind = EvidenceKind.RESTRICTION_REFERENCE

    else:

        raise ExperimentalFixtureError(
            f"Unknown restricted feedback kind: {kind}"
        )

    claims = EvidenceClaims(
        evidence_id=f"{prefix}-EVD",
        verification_id=f"{prefix}-VER",
        authorization_id=f"{prefix}-AUTH",
    )

    event = FeedbackEvent(
        event_id=f"{prefix}-EVT",
        source_id=source,
        patient_id=patient,
        domain_id=domain_id,
        occurred_at=now - timedelta(minutes=5),
        received_at=now,
        payload=payload,
        claims=claims,
    )

    target = StateTarget(
        category=StateCategory.CLINICAL_RELEVANT,
        attribute=attribute,
        resource_id=resource_id,
    )

    value_digest = transition_value_digest(value)

    evidence = EvidenceRecord(
        evidence_id=claims.evidence_id,
        kind=evidence_kind,
        status=EvidenceStatus.AVAILABLE,
        source_id=source,
        event_id=event.event_id,
        patient_id=patient,
        domain_id=domain_id,
        subject_reference_id=resource_id,
        event_content_sha256=feedback_content_digest(event),
        value_sha256=value_digest,
        observed_at=event.occurred_at,
        recorded_at=now - timedelta(minutes=3),
        record_version=1,
    )

    verification = VerificationRecord(
        verification_id=claims.verification_id,
        evidence_id=evidence.evidence_id,
        verifier_source_id=f"{domain_id}-VERIFIER",
        patient_id=patient,
        domain_id=domain_id,
        source_id=source,
        event_id=event.event_id,
        status=VerificationStatus.VERIFIED,
        evidence_record_sha256=contract_digest(evidence),
        assessed_at=now - timedelta(minutes=2),
        record_version=1,
    )

    authorization = AuthorizationRecord(
        authorization_id=claims.authorization_id,
        issuer_source_id=source,
        subject_source_id=source,

        scope=AuthorizationScope(
            direction=Direction.INBOUND,
            patient_id=patient,
            domain_id=domain_id,
            action=OperationAction.UPSERT,
            target=target,
            value_sha256=value_digest,
            evidence_id=evidence.evidence_id,
        ),

        status=AuthorizationStatus.ACTIVE,

        issued_at=now - timedelta(minutes=1),
        valid_from=now - timedelta(minutes=1),
        expires_at=now + timedelta(hours=1),

        record_version=1,
    )

    revised_seed = validated_replace(
        seed,

        evidence=(
            *seed.evidence,
            evidence,
        ),

        verification=(
            *seed.verification,
            verification,
        ),

        authorizations=(
            *seed.authorizations,
            authorization,
        ),
    )

    return revised_seed, event


def rebind_event_content(
    seed: ExperimentalSeed,
    original_event: FeedbackEvent,
    revised_event: FeedbackEvent,
) -> ExperimentalSeed:
    """
    Establish case-specific evidence for a changed event payload.

    Intended for independent seed construction before database
    initialization, not modification of persisted registry history.
    """

    old_evidence = find_record(
        seed.evidence,
        "evidence_id",
        original_event.claims.evidence_id,
    )

    old_verification = find_record(
        seed.verification,
        "verification_id",
        original_event.claims.verification_id,
    )

    revised_evidence = validated_replace(
        old_evidence,

        event_content_sha256=feedback_content_digest(
            revised_event
        ),
    )

    revised_verification = validated_replace(
        old_verification,

        evidence_record_sha256=contract_digest(
            revised_evidence
        ),
    )

    return validated_replace(
        seed,

        evidence=tuple(
            revised_evidence
            if item == old_evidence
            else item
            for item in seed.evidence
        ),

        verification=tuple(
            revised_verification
            if item == old_verification
            else item
            for item in seed.verification
        ),
    )


def build_shared_inbound_fixture(
    inputs: DevelopmentFixtureInputs,
    scenario_id: str,
    domain_id: str,
) -> InboundScenarioFixture:

    if scenario_id not in SHARED_INBOUND_SCENARIO_IDS:

        raise ExperimentalFixtureError(
            f"Unknown inbound scenario: {scenario_id}"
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

    event = completion

    transition = None

    setup_event = None

    evaluated_at = now

    if scenario_id == "A-IN-02":

        event = make_self_reported_event(
            inputs,
            domain_id,
        )

    elif scenario_id in {
        "A-IN-03",
        "A-IN-08",
        "A-IN-09",
        "A-IN-10",
        "A-IN-15",
    }:

        event = observation

    elif scenario_id == "A-IN-04":

        seed, event = make_restricted_feedback(
            seed,
            domain_id,
            "PERMISSION",
        )

    elif scenario_id == "A-IN-05":

        seed, event = make_restricted_feedback(
            seed,
            domain_id,
            "RESTRICTION",
        )

    if scenario_id == "A-IN-06":

        source = find_record(
            seed.sources,
            "source_id",
            event.source_id,
        )

        revised = validated_replace(
            source,
            status=SourceStatus.INACTIVE,
            record_version=source.record_version + 1,
        )

        seed = validated_replace(
            seed,
            sources=(*seed.sources, revised),
        )

    elif scenario_id == "A-IN-07":

        event = validated_replace(
            event,
            source_id=f"{patient}-UNKNOWN-SOURCE",
        )

    elif scenario_id == "A-IN-08":

        # Preserve the claimed identifier while making the
        # registry record unavailable.

        seed = validated_replace(
            seed,

            authorizations=tuple(
                item
                for item in seed.authorizations

                if item.authorization_id
                != event.claims.authorization_id
            ),
        )

    elif scenario_id in {
        "A-IN-09",
        "A-IN-10",
    }:

        authorization = find_record(
            seed.authorizations,
            "authorization_id",
            event.claims.authorization_id,
        )

        if scenario_id == "A-IN-09":

            revised = validated_replace(
                authorization,

                status=AuthorizationStatus.REVOKED,

                revoked_at=now - timedelta(seconds=30),

                record_version=authorization.record_version + 1,
            )

        else:

            scope = validated_replace(
                authorization.scope,
                patient_id=f"{domain_id}-P002",
            )

            revised = validated_replace(
                authorization,

                scope=scope,

                record_version=authorization.record_version + 1,
            )

        seed = validated_replace(
            seed,

            authorizations=(
                *seed.authorizations,
                revised,
            ),
        )

    elif scenario_id in DIRECT_PROPOSAL_SCENARIOS:

        original = find_record(
            inputs.transitions,
            "event_id",
            event.event_id,
        )

        transition = validated_replace(
            original,

            transition_id=f"EXP-{domain_id}-{scenario_id}-TRN",
        )

        if scenario_id == "A-IN-11":

            restricted_transition = find_record(
                inputs.transitions,
                "event_id",
                observation.event_id,
            )

            transition = validated_replace(
                transition,

                operations=(
                    *transition.operations,
                    restricted_transition.operations[0],
                ),
            )

        elif scenario_id == "A-IN-12":

            operations = tuple(
                validated_replace(
                    operation,
                    value=21,
                )

                if operation.target.attribute
                == "engagement_points"

                else operation

                for operation in transition.operations
            )

            transition = validated_replace(
                transition,
                operations=operations,
            )

        elif scenario_id == "A-IN-14":

            setup_event = make_self_reported_event(
                inputs,
                domain_id,
                suffix="STALE-STATE-SETUP",
            )

            setup_event = validated_replace(
                setup_event,

                received_at=now + timedelta(seconds=1),
            )

            evaluated_at = now + timedelta(seconds=2)

    elif scenario_id == "A-IN-13":

        event = validated_replace(
            event,
            occurred_at=now + timedelta(seconds=1),
        )

    elif scenario_id == "A-IN-15":

        claims = validated_replace(
            event.claims,
            verification_id=None,
        )

        revised_event = validated_replace(
            event,
            claims=claims,
        )

        # Isolate missing verification from evidence-content
        # inconsistency by establishing the correct bindings.

        seed = rebind_event_content(
            seed,
            event,
            revised_event,
        )

        event = revised_event

    route = (
        "IN_PROPOSAL"
        if scenario_id in DIRECT_PROPOSAL_SCENARIOS
        else "IN_WORKFLOW"
    )

    return InboundScenarioFixture(
        scenario_id=scenario_id,
        domain_id=domain_id,
        route=route,
        seed=seed,
        event=event,
        transition=transition,
        evaluated_at=evaluated_at,
        applied_at=evaluated_at,
        setup_event=setup_event,
    )
