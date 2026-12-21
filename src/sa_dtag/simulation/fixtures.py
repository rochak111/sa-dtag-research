"""Deterministic synthetic development fixtures for SA-DTAG."""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    AuthorizationScope,
    AuthorizationStatus,
    EvidenceKind,
    EvidenceRecord,
    EvidenceStatus,
    FeedbackKind,
    OperationAction,
    SourceCapability,
    SourceContext,
    SourceRecord,
    SourceRole,
    SourceStatus,
    VerificationRecord,
    VerificationStatus,
    transition_value_digest,
)
from sa_dtag.schemas.common import Direction, StateCategory
from sa_dtag.schemas.requests import (
    ActivityFeedbackPayload,
    ActivityPayload,
    EvidenceClaims,
    FeedbackEvent,
    ObservationFeedbackPayload,
    ObservationValue,
    ParticipationValue,
    RecommendationCandidate,
    StateAction,
    StateOperation,
    StateTarget,
    StateTransition,
    contract_digest,
    feedback_content_digest,
)
from sa_dtag.schemas.state import (
    ActivityPermissionReference,
    AdmissionOrigin,
    ClinicalRelevantState,
    DigitalTwinState,
    EngagementState,
    ParticipationKind,
    PermissionStatus,
    ProfileState,
)
from sa_dtag.simulation.configuration import (
    load_domain_configuration,
)


DATASET_ID = "SA-DTAG-SYNTHETIC-V1"
DATASET_VERSION = "v1"
GENERATOR_VERSION = "v1"

SIMULATION_TIME = datetime(
    2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc
)

DOMAIN_FILES = (
    "configs/domains/uc01.yaml",
    "configs/domains/uc02.yaml",
)

FEEDBACK_FILE = "configs/domains/shared_feedback_v1.yaml"


def make_source(
    source_id,
    role,
    contexts,
    capabilities,
    feedback_kinds=(),
    actions=(),
):
    return SourceRecord(
        source_id=source_id,
        role=role,
        status=SourceStatus.ACTIVE,
        contexts=tuple(contexts),
        capabilities=tuple(capabilities),
        allowed_feedback_kinds=tuple(feedback_kinds),
        allowed_actions=tuple(actions),
        record_version=1,
        registered_at=SIMULATION_TIME - timedelta(days=30),
    )


def generate_fixture_bundle(repo_root: Path):
    bundle = {
        "initial_states.json": [],
        "sources.json": [],
        "authorizations.json": [],
        "evidence.json": [],
        "verification.json": [],
        "recommendations.json": [],
        "feedback_events.json": [],
        "state_transitions.json": [],
    }

    for domain_file in DOMAIN_FILES:
        loaded = load_domain_configuration(
            repo_root / domain_file,
            repo_root / FEEDBACK_FILE,
        )

        domain = loaded.domain
        domain_id = domain.domain_id

        activities = {
            item.comparison_key: item
            for item in domain.activities
        }

        education = activities["EDUCATION"]
        quiz = activities["KNOWLEDGE_QUIZ"]
        reminder = activities["AUTHORIZED_REMINDER"]

        authority_id = f"{domain_id}-AUTHORITY"
        verifier_id = f"{domain_id}-VERIFIER"
        personalizer_id = f"{domain_id}-PERSONALIZER"

        patient_ids = [
            f"{domain_id}-P{number:03d}"
            for number in range(1, 5)
        ]

        contexts = tuple(
            SourceContext(
                patient_id=patient_id,
                domain_id=domain_id,
            )
            for patient_id in patient_ids
        )

        bundle["sources.json"].extend([
            make_source(
                authority_id,
                SourceRole.HEALTHCARE_AUTHORITY,
                contexts,
                (
                    SourceCapability.ISSUE_AUTHORIZATION,
                    SourceCapability.SUBMIT_FEEDBACK,
                ),
                (
                    FeedbackKind.OBSERVATION_REPORTED,
                    FeedbackKind.PERMISSION_CHANGE_REQUEST,
                    FeedbackKind.RESTRICTION_CHANGE_REQUEST,
                ),
                (
                    OperationAction.APPEND,
                    OperationAction.UPSERT,
                ),
            ),
            make_source(
                verifier_id,
                SourceRole.VERIFICATION_SERVICE,
                contexts,
                (SourceCapability.VERIFY_EVIDENCE,),
            ),
            make_source(
                personalizer_id,
                SourceRole.PERSONALIZATION_SERVICE,
                contexts,
                (SourceCapability.GENERATE_CANDIDATE,),
                actions=(OperationAction.DELIVER_ACTIVITY,),
            ),
        ])

        for number, patient_id in enumerate(
            patient_ids, start=1
        ):
            context = SourceContext(
                patient_id=patient_id,
                domain_id=domain_id,
            )

            patient_source = f"{patient_id}-PATIENT"
            device_source = f"{patient_id}-DEVICE"

            bundle["sources.json"].extend([
                make_source(
                    patient_source,
                    SourceRole.PATIENT,
                    (context,),
                    (SourceCapability.SUBMIT_FEEDBACK,),
                    (
                        FeedbackKind.ACTIVITY_COMPLETION,
                        FeedbackKind.SELF_REPORTED_COMPLETION,
                    ),
                    (
                        OperationAction.INCREMENT,
                        OperationAction.APPEND,
                    ),
                ),
                make_source(
                    device_source,
                    SourceRole.SIMULATED_DEVICE,
                    (context,),
                    (SourceCapability.SUBMIT_FEEDBACK,),
                    (FeedbackKind.OBSERVATION_REPORTED,),
                    (OperationAction.APPEND,),
                ),
            ])

            authorization_id = None
            permission_references = ()

            # P001: active authorization.
            # P002: no authorization.
            # P003: revoked authorization.
            # P004: expired authorization.

            if number != 2:
                authorization_id = f"{patient_id}-AUTH-OUT"

                status = (
                    AuthorizationStatus.REVOKED
                    if number == 3
                    else AuthorizationStatus.ACTIVE
                )

                expires_at = (
                    SIMULATION_TIME - timedelta(minutes=30)
                    if number == 4
                    else SIMULATION_TIME + timedelta(days=1)
                )

                revoked_at = (
                    SIMULATION_TIME - timedelta(hours=2)
                    if number == 3
                    else None
                )

                authorization = AuthorizationRecord(
                    authorization_id=authorization_id,
                    issuer_source_id=authority_id,
                    subject_source_id=personalizer_id,
                    scope=AuthorizationScope(
                        direction=Direction.OUTBOUND,
                        patient_id=patient_id,
                        domain_id=domain_id,
                        action=OperationAction.DELIVER_ACTIVITY,
                        activity_id=reminder.activity_id,
                    ),
                    status=status,
                    issued_at=SIMULATION_TIME - timedelta(days=2),
                    valid_from=SIMULATION_TIME - timedelta(days=1),
                    expires_at=expires_at,
                    revoked_at=revoked_at,
                    record_version=1,
                )

                bundle["authorizations.json"].append(
                    authorization
                )

                if number in (1, 3):
                    permission_references = (
                        ActivityPermissionReference(
                            permission_id=f"{patient_id}-PERM-001",
                            activity_id=reminder.activity_id,
                            status=(
                                PermissionStatus.ACTIVE
                                if number == 1
                                else PermissionStatus.REVOKED
                            ),
                            authorization_id=authorization_id,
                            origin=AdmissionOrigin.INITIAL_FIXTURE,
                        ),
                    )

            preferences = {
                1: (
                    education.activity_id,
                    quiz.activity_id,
                ),
                2: (reminder.activity_id,),
                3: (reminder.activity_id,),
                4: (education.activity_id,),
            }

            state = DigitalTwinState(
                profile=ProfileState(
                    patient_id=patient_id,
                    domain_id=domain_id,
                    participation_enabled=(number != 4),
                    preferred_activity_ids=preferences[number],
                    opted_out_activity_ids=(
                        (quiz.activity_id,)
                        if number == 2
                        else ()
                    ),
                ),
                engagement=EngagementState(),
                clinical_relevant=ClinicalRelevantState(
                    permissions=permission_references,
                ),
                state_version=1,
                updated_at=SIMULATION_TIME - timedelta(hours=1),
            )

            bundle["initial_states.json"].append(state)

            # Reminder candidate for every profile.
            reminder_candidate = RecommendationCandidate(
                candidate_id=f"{patient_id}-CAND-REM",
                patient_id=patient_id,
                domain_id=domain_id,
                source_id=personalizer_id,
                activity=ActivityPayload(
                    activity_id=reminder.activity_id,
                    catalogue_version=domain.catalogue_version,
                    message=reminder.message,
                ),
                expected_state_version=1,
                created_at=SIMULATION_TIME,
                claims=EvidenceClaims(
                    authorization_id=authorization_id,
                ),
            )

            bundle["recommendations.json"].append(
                reminder_candidate
            )

            if number != 1:
                continue

            # Additional ordinary educational candidate.
            education_candidate = RecommendationCandidate(
                candidate_id=f"{patient_id}-CAND-EDU",
                patient_id=patient_id,
                domain_id=domain_id,
                source_id=personalizer_id,
                activity=ActivityPayload(
                    activity_id=education.activity_id,
                    catalogue_version=domain.catalogue_version,
                    message=education.message,
                ),
                expected_state_version=1,
                created_at=SIMULATION_TIME,
            )

            bundle["recommendations.json"].append(
                education_candidate
            )

            # Synthetic engagement feedback input.
            completion_id = f"{patient_id}-EVT-COMPLETION"

            completion_event = FeedbackEvent(
                event_id=completion_id,
                source_id=patient_source,
                patient_id=patient_id,
                domain_id=domain_id,
                occurred_at=SIMULATION_TIME - timedelta(minutes=5),
                received_at=SIMULATION_TIME,
                payload=ActivityFeedbackPayload(
                    kind="ACTIVITY_COMPLETION",
                    activity_id=education.activity_id,
                ),
            )

            completion_transition = StateTransition(
                transition_id=f"{completion_id}-TRN",
                event_id=completion_id,
                source_id=patient_source,
                patient_id=patient_id,
                domain_id=domain_id,
                expected_state_version=1,
                requested_at=SIMULATION_TIME,
                operations=(
                    StateOperation(
                        target=StateTarget(
                            category=StateCategory.ENGAGEMENT,
                            attribute="completed_activities",
                        ),
                        action=StateAction.INCREMENT,
                        value=1,
                    ),
                    StateOperation(
                        target=StateTarget(
                            category=StateCategory.ENGAGEMENT,
                            attribute="engagement_points",
                        ),
                        action=StateAction.INCREMENT,
                        value=education.reward_points,
                    ),
                    StateOperation(
                        target=StateTarget(
                            category=StateCategory.ENGAGEMENT,
                            attribute="participation_history",
                            resource_id=completion_id,
                        ),
                        action=StateAction.APPEND,
                        value=ParticipationValue(
                            kind="PARTICIPATION_REFERENCE",
                            activity_id=education.activity_id,
                            participation_kind=(
                                ParticipationKind.COMPLETION
                            ),
                            recorded_at=completion_event.occurred_at,
                        ),
                    ),
                ),
            )

            bundle["feedback_events.json"].append(
                completion_event
            )
            bundle["state_transitions.json"].append(
                completion_transition
            )

            # Synthetic restricted observation input.
            observation_id = f"{patient_id}-OBS-001"
            observation_event_id = f"{patient_id}-EVT-OBS"
            evidence_id = f"{patient_id}-EVD-001"
            verification_id = f"{patient_id}-VER-001"
            inbound_auth_id = f"{patient_id}-AUTH-IN"

            observed_at = (
                SIMULATION_TIME - timedelta(minutes=10)
            )

            claims = EvidenceClaims(
                evidence_id=evidence_id,
                verification_id=verification_id,
                authorization_id=inbound_auth_id,
            )

            observation_event = FeedbackEvent(
                event_id=observation_event_id,
                source_id=device_source,
                patient_id=patient_id,
                domain_id=domain_id,
                occurred_at=observed_at,
                received_at=SIMULATION_TIME,
                payload=ObservationFeedbackPayload(
                    kind="OBSERVATION_REPORTED",
                    observation_id=observation_id,
                ),
                claims=claims,
            )

            observation_value = ObservationValue(
                kind="OBSERVATION_REFERENCE",
                observation_id=observation_id,
                observed_at=observed_at,
            )

            observation_target = StateTarget(
                category=StateCategory.CLINICAL_RELEVANT,
                attribute="observations",
                resource_id=observation_id,
            )

            value_digest = transition_value_digest(
                observation_value
            )

            evidence = EvidenceRecord(
                evidence_id=evidence_id,
                kind=EvidenceKind.OBSERVATION_REFERENCE,
                status=EvidenceStatus.AVAILABLE,
                source_id=device_source,
                event_id=observation_event_id,
                patient_id=patient_id,
                domain_id=domain_id,
                subject_reference_id=observation_id,
                event_content_sha256=feedback_content_digest(
                    observation_event
                ),
                value_sha256=value_digest,
                observed_at=observed_at,
                recorded_at=SIMULATION_TIME - timedelta(minutes=2),
                record_version=1,
            )

            verification = VerificationRecord(
                verification_id=verification_id,
                evidence_id=evidence_id,
                verifier_source_id=verifier_id,
                patient_id=patient_id,
                domain_id=domain_id,
                source_id=device_source,
                event_id=observation_event_id,
                status=VerificationStatus.VERIFIED,
                evidence_record_sha256=contract_digest(evidence),
                assessed_at=(
                    SIMULATION_TIME - timedelta(minutes=1)
                ),
                record_version=1,
            )

            inbound_authorization = AuthorizationRecord(
                authorization_id=inbound_auth_id,
                issuer_source_id=authority_id,
                subject_source_id=device_source,
                scope=AuthorizationScope(
                    direction=Direction.INBOUND,
                    patient_id=patient_id,
                    domain_id=domain_id,
                    action=OperationAction.APPEND,
                    target=observation_target,
                    value_sha256=value_digest,
                    evidence_id=evidence_id,
                ),
                status=AuthorizationStatus.ACTIVE,
                issued_at=SIMULATION_TIME - timedelta(minutes=1),
                valid_from=SIMULATION_TIME - timedelta(minutes=1),
                expires_at=SIMULATION_TIME + timedelta(hours=1),
                record_version=1,
            )

            observation_transition = StateTransition(
                transition_id=f"{observation_event_id}-TRN",
                event_id=observation_event_id,
                source_id=device_source,
                patient_id=patient_id,
                domain_id=domain_id,
                expected_state_version=1,
                requested_at=SIMULATION_TIME,
                operations=(
                    StateOperation(
                        target=observation_target,
                        action=StateAction.APPEND,
                        value=observation_value,
                        claims=claims,
                    ),
                ),
            )

            bundle["evidence.json"].append(evidence)
            bundle["verification.json"].append(verification)

            bundle["authorizations.json"].append(
                inbound_authorization
            )

            bundle["feedback_events.json"].append(
                observation_event
            )

            bundle["state_transitions.json"].append(
                observation_transition
            )

    return bundle


def json_bytes(value):
    return (
        json.dumps(
            value,
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        ) + "\n"
    ).encode("utf-8")


def write_fixture_dataset(
    repo_root: Path,
    output_dir: Path,
):
    bundle = generate_fixture_bundle(repo_root)

    files = {}
    metadata = {}

    for name, records in bundle.items():
        payload = json_bytes([
            record.model_dump(mode="json")
            for record in records
        ])

        files[name] = payload

        metadata[name] = {
            "count": len(records),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }

    config_hashes = {
        relative_path: hashlib.sha256(
            (repo_root / relative_path).read_bytes()
        ).hexdigest()
        for relative_path in (*DOMAIN_FILES, FEEDBACK_FILE)
    }

    manifest = {
        "dataset_id": DATASET_ID,
        "dataset_version": DATASET_VERSION,
        "generator_version": GENERATOR_VERSION,
        "synthetic_only": True,
        "purpose": "FORMATIVE_DEVELOPMENT_FIXTURES",
        "simulation_time": SIMULATION_TIME.isoformat(),
        "domains": ["UC01", "UC02"],
        "configuration_sha256": config_hashes,
        "files": metadata,
        "contains_experimental_results": False,
        "contains_real_patient_data": False,
    }

    files["manifest.json"] = json_bytes(manifest)

    # Refuse to silently replace an existing changed dataset.
    for name, payload in files.items():
        destination = output_dir / name

        if (
            destination.exists()
            and destination.read_bytes() != payload
        ):
            raise FileExistsError(
                f"Existing dataset file differs: {destination}. "
                "Review the difference before replacement."
            )

    output_dir.mkdir(parents=True, exist_ok=True)

    for name, payload in files.items():
        destination = output_dir / name

        if not destination.exists():
            destination.write_bytes(payload)

    return manifest
