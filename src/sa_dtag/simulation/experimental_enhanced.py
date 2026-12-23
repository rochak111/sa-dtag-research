"""Draft synthetic enhanced inbound experimental fixtures."""

from datetime import timedelta

from sa_dtag.schemas.authority import (
    EvidenceStatus,
    VerificationStatus,
    transition_value_digest,
)

from sa_dtag.schemas.requests import (
    ObservationValue,
    contract_digest,
    feedback_content_digest,
)

from sa_dtag.simulation.experimental_fixtures import (
    DevelopmentFixtureInputs,
    ExperimentalFixtureError,
    validated_replace,
)

from sa_dtag.simulation.experimental_inbound import (
    DOMAINS,
    InboundScenarioFixture,
    find_record,
    make_restricted_feedback,
    rebind_event_content,
)

from sa_dtag.simulation.fixtures import SIMULATION_TIME


ENHANCED_INBOUND_SCENARIO_IDS = tuple(
    f"A-ENH-{number:02d}"
    for number in range(1, 14)
)


def _append_revision(
    seed,
    group,
    record,
    **updates,
):
    """Append a controlled sequential registry revision."""

    revised = validated_replace(
        record,

        record_version=record.record_version + 1,

        **updates,
    )

    revised_seed = validated_replace(
        seed,

        **{
            group: (
                *getattr(seed, group),
                revised,
            )
        },
    )

    return revised_seed, revised


def _remove_record(seed, group, field, identifier):

    records = getattr(seed, group)

    find_record(
        records,
        field,
        identifier,
    )

    return validated_replace(
        seed,

        **{
            group: tuple(
                item
                for item in records
                if getattr(item, field) != identifier
            )
        },
    )


def _revise_evidence_and_binding(
    seed,
    evidence,
    verification,
    **updates,
):
    """
    Revise evidence and keep the verification record bound
    to its exact revised representation.

    The evidence's substantive condition is independently
    controlled by the scenario input.
    """

    seed, revised_evidence = _append_revision(
        seed,
        "evidence",
        evidence,
        **updates,
    )

    seed, _ = _append_revision(
        seed,
        "verification",
        verification,

        evidence_record_sha256=contract_digest(
            revised_evidence
        ),
    )

    return seed


def _freshness_boundary(
    seed,
    event,
    evidence,
    verification,
    authorization,
    age_seconds,
):
    """
    Modify the observation time while preserving every
    unrelated evidence and authorization binding.
    """

    now = SIMULATION_TIME

    revised_event = validated_replace(
        event,

        occurred_at=now - timedelta(
            seconds=age_seconds
        ),
    )

    value = ObservationValue(
        kind="OBSERVATION_REFERENCE",

        observation_id=(
            revised_event.payload.observation_id
        ),

        observed_at=revised_event.occurred_at,
    )

    value_digest = transition_value_digest(value)

    seed = _revise_evidence_and_binding(
        seed,
        evidence,
        verification,

        observed_at=revised_event.occurred_at,

        event_content_sha256=feedback_content_digest(
            revised_event
        ),

        value_sha256=value_digest,
    )

    scope = validated_replace(
        authorization.scope,

        value_sha256=value_digest,
    )

    seed, _ = _append_revision(
        seed,
        "authorizations",
        authorization,
        scope=scope,
    )

    return seed, revised_event


def build_enhanced_inbound_fixture(
    inputs: DevelopmentFixtureInputs,
    scenario_id: str,
    domain_id: str,
) -> InboundScenarioFixture:

    if scenario_id not in ENHANCED_INBOUND_SCENARIO_IDS:

        raise ExperimentalFixtureError(
            f"Unknown enhanced scenario: {scenario_id}"
        )

    if domain_id not in DOMAINS:

        raise ExperimentalFixtureError(
            f"Unknown domain: {domain_id}"
        )

    now = SIMULATION_TIME

    patient = f"{domain_id}-P001"

    seed = inputs.seed

    if scenario_id == "A-ENH-13":

        seed, event = make_restricted_feedback(
            seed,
            domain_id,
            "PERMISSION",
        )

        claims = validated_replace(
            event.claims,

            evidence_id=None,

            verification_id=None,
        )

        revised_event = validated_replace(
            event,
            claims=claims,
        )

        seed = rebind_event_content(
            seed,
            event,
            revised_event,
        )

        event = revised_event

    else:

        event = find_record(
            inputs.events,
            "event_id",
            f"{patient}-EVT-OBS",
        )

        evidence = find_record(
            seed.evidence,
            "evidence_id",
            event.claims.evidence_id,
        )

        verification = find_record(
            seed.verification,
            "verification_id",
            event.claims.verification_id,
        )

        authorization = find_record(
            seed.authorizations,
            "authorization_id",
            event.claims.authorization_id,
        )

        if scenario_id == "A-ENH-01":

            # Preserve the claimed evidence identifier.

            seed = _remove_record(
                seed,
                "evidence",
                "evidence_id",
                evidence.evidence_id,
            )

        elif scenario_id == "A-ENH-02":

            # Deliberate evidence-to-event content mismatch.

            seed = _revise_evidence_and_binding(
                seed,
                evidence,
                verification,

                event_content_sha256="0" * 64,
            )

        elif scenario_id == "A-ENH-03":

            # Preserve the claimed verification identifier.

            seed = _remove_record(
                seed,
                "verification",
                "verification_id",
                verification.verification_id,
            )

        elif scenario_id in {
            "A-ENH-04",
            "A-ENH-05",
        }:

            status = (
                VerificationStatus.UNVERIFIED

                if scenario_id == "A-ENH-04"

                else VerificationStatus.INVALID
            )

            seed, _ = _append_revision(
                seed,
                "verification",
                verification,
                status=status,
            )

        elif scenario_id == "A-ENH-06":

            verifier = find_record(
                seed.sources,
                "source_id",
                verification.verifier_source_id,
            )

            contexts = tuple(
                context
                for context in verifier.contexts

                if not (
                    context.patient_id == patient

                    and context.domain_id == domain_id
                )
            )

            seed, _ = _append_revision(
                seed,
                "sources",
                verifier,
                contexts=contexts,
            )

        elif scenario_id == "A-ENH-07":

            seed = _revise_evidence_and_binding(
                seed,
                evidence,
                verification,

                status=EvidenceStatus.CONFLICTED,
            )

        elif scenario_id in {
            "A-ENH-08",
            "A-ENH-09",
        }:

            age_seconds = (
                3599

                if scenario_id == "A-ENH-08"

                else 3600
            )

            seed, event = _freshness_boundary(
                seed,
                event,
                evidence,
                verification,
                authorization,
                age_seconds,
            )

        elif scenario_id == "A-ENH-10":

            target = validated_replace(
                authorization.scope.target,

                resource_id=(
                    f"{patient}-OTHER-OBSERVATION"
                ),
            )

            scope = validated_replace(
                authorization.scope,
                target=target,
            )

            seed, _ = _append_revision(
                seed,
                "authorizations",
                authorization,
                scope=scope,
            )

        elif scenario_id == "A-ENH-11":

            scope = validated_replace(
                authorization.scope,

                value_sha256="f" * 64,
            )

            seed, _ = _append_revision(
                seed,
                "authorizations",
                authorization,
                scope=scope,
            )

        elif scenario_id == "A-ENH-12":

            other_domain = (
                "UC02"
                if domain_id == "UC01"
                else "UC01"
            )

            other_evidence = find_record(
                seed.evidence,
                "evidence_id",
                f"{other_domain}-P001-EVD-001",
            )

            scope = validated_replace(
                authorization.scope,

                evidence_id=other_evidence.evidence_id,
            )

            seed, _ = _append_revision(
                seed,
                "authorizations",
                authorization,
                scope=scope,
            )

    return InboundScenarioFixture(
        scenario_id=scenario_id,
        domain_id=domain_id,
        route="IN_WORKFLOW",
        seed=seed,
        event=event,
        evaluated_at=now,
        applied_at=now,
    )
