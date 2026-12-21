"""Structural and referential validation of synthetic fixtures."""

import hashlib
import json
from pathlib import Path

from pydantic import ValidationError

from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    EvidenceRecord,
    FeedbackKind,
    SourceCapability,
    SourceRecord,
    SourceRole,
    VerificationRecord,
    transition_value_digest,
)
from sa_dtag.schemas.common import Direction, StateCategory
from sa_dtag.schemas.requests import (
    FeedbackEvent,
    ObservationValue,
    ParticipationValue,
    RecommendationCandidate,
    StateTransition,
    contract_digest,
    feedback_content_digest,
)
from sa_dtag.schemas.state import DigitalTwinState
from sa_dtag.simulation.configuration import (
    load_domain_configuration,
)
from sa_dtag.simulation.fixtures import (
    DATASET_ID,
    DATASET_VERSION,
    DOMAIN_FILES,
    FEEDBACK_FILE,
    SIMULATION_TIME,
)


class DatasetValidationError(ValueError):
    """Raised when a synthetic dataset is inconsistent."""


RECORD_SCHEMAS = {
    "initial_states.json": DigitalTwinState,
    "sources.json": SourceRecord,
    "authorizations.json": AuthorizationRecord,
    "evidence.json": EvidenceRecord,
    "verification.json": VerificationRecord,
    "recommendations.json": RecommendationCandidate,
    "feedback_events.json": FeedbackEvent,
    "state_transitions.json": StateTransition,
}


def require(condition, message):
    if not condition:
        raise DatasetValidationError(message)


def enum_value(value):
    return getattr(value, "value", value)


def sha256_bytes(payload):
    return hashlib.sha256(payload).hexdigest()


def unique_json_object(pairs):
    result = {}

    for key, value in pairs:
        require(
            key not in result,
            f"Duplicate JSON key: {key}",
        )
        result[key] = value

    return result


def reject_json_constant(value):
    raise DatasetValidationError(
        f"Invalid JSON constant: {value}"
    )


def read_json(path):
    try:
        payload = path.read_bytes()

        document = json.loads(
            payload,
            object_pairs_hook=unique_json_object,
            parse_constant=reject_json_constant,
        )

        return payload, document

    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DatasetValidationError(
            f"Cannot read JSON file {path.name}: {exc}"
        ) from exc


def index_records(records, identifier, label):
    result = {}

    for record in records:
        key = getattr(record, identifier)

        require(
            key not in result,
            f"Duplicate {label} identifier: {key}",
        )

        result[key] = record

    return result


def validate_fixture_dataset(
    repo_root: Path,
    dataset_dir: Path,
):
    _, manifest = read_json(dataset_dir / "manifest.json")

    require(
        isinstance(manifest, dict),
        "Manifest must be a JSON object",
    )

    require(
        manifest.get("dataset_id") == DATASET_ID,
        "Unexpected dataset identifier",
    )

    require(
        manifest.get("dataset_version") == DATASET_VERSION,
        "Unexpected dataset version",
    )

    require(
        manifest.get("synthetic_only") is True,
        "Dataset must be synthetic",
    )

    require(
        manifest.get("contains_real_patient_data") is False,
        "Real patient data is not permitted",
    )

    require(
        manifest.get("contains_experimental_results") is False,
        "Development fixtures must not contain results",
    )

    require(
        manifest.get("purpose")
        == "FORMATIVE_DEVELOPMENT_FIXTURES",
        "Unexpected dataset purpose",
    )

    require(
        manifest.get("simulation_time")
        == SIMULATION_TIME.isoformat(),
        "Unexpected simulation reference time",
    )

    require(
        manifest.get("domains") == ["UC01", "UC02"],
        "Unexpected domain coverage",
    )

    file_metadata = manifest.get("files")

    require(
        isinstance(file_metadata, dict),
        "Invalid manifest file metadata",
    )

    require(
        set(file_metadata) == set(RECORD_SCHEMAS),
        "Unexpected dataset file list",
    )

    config_metadata = manifest.get("configuration_sha256")

    require(
        isinstance(config_metadata, dict),
        "Invalid configuration metadata",
    )

    config_paths = (*DOMAIN_FILES, FEEDBACK_FILE)

    require(
        set(config_metadata) == set(config_paths),
        "Unexpected configuration file list",
    )

    for relative_path in config_paths:
        path = repo_root / relative_path

        require(
            path.is_file(),
            f"Missing configuration: {relative_path}",
        )

        require(
            sha256_bytes(path.read_bytes())
            == config_metadata[relative_path],
            f"Configuration checksum mismatch: {relative_path}",
        )

    bundle = {}

    for filename, schema in RECORD_SCHEMAS.items():
        payload, records = read_json(
            dataset_dir / filename
        )

        metadata = file_metadata[filename]

        require(
            isinstance(metadata, dict),
            f"Invalid metadata: {filename}",
        )

        require(
            sha256_bytes(payload) == metadata.get("sha256"),
            f"Dataset checksum mismatch: {filename}",
        )

        require(
            isinstance(records, list),
            f"Expected record list: {filename}",
        )

        require(
            type(metadata.get("count")) is int
            and metadata["count"] == len(records),
            f"Record count mismatch: {filename}",
        )

        parsed = []

        for position, record in enumerate(records):
            try:
                parsed.append(
                    schema.model_validate(record)
                )
            except ValidationError as exc:
                raise DatasetValidationError(
                    f"Schema validation failed: "
                    f"{filename}[{position}]: {exc}"
                ) from exc

        bundle[filename] = parsed

    validate_references(repo_root, bundle)

    return manifest, bundle


def validate_references(repo_root, bundle):
    domains = {}
    catalogues = {}
    activities = {}

    for config_path in DOMAIN_FILES:
        loaded = load_domain_configuration(
            repo_root / config_path,
            repo_root / FEEDBACK_FILE,
        )

        domain_id = loaded.domain.domain_id

        domains[domain_id] = loaded.domain

        catalogues[domain_id] = {
            enum_value(definition.kind): definition
            for definition in loaded.feedback_catalogue.definitions
        }

        activities[domain_id] = {
            activity.activity_id: activity
            for activity in loaded.domain.activities
        }

    states = index_records(
        bundle["initial_states.json"],
        "patient_id",
        "patient",
    )

    sources = index_records(
        bundle["sources.json"],
        "source_id",
        "source",
    )

    authorizations = index_records(
        bundle["authorizations.json"],
        "authorization_id",
        "authorization",
    )

    evidence_records = index_records(
        bundle["evidence.json"],
        "evidence_id",
        "evidence",
    )

    verification_records = index_records(
        bundle["verification.json"],
        "verification_id",
        "verification",
    )

    candidates = index_records(
        bundle["recommendations.json"],
        "candidate_id",
        "candidate",
    )

    events = index_records(
        bundle["feedback_events.json"],
        "event_id",
        "event",
    )

    transitions = index_records(
        bundle["state_transitions.json"],
        "transition_id",
        "transition",
    )

    def get_state(patient_id, domain_id):
        require(
            patient_id in states,
            f"Unknown patient: {patient_id}",
        )

        state = states[patient_id]

        require(
            state.domain_id == domain_id,
            f"Patient domain mismatch: {patient_id}",
        )

        return state

    def get_source(source_id, patient_id, domain_id):
        require(
            source_id in sources,
            f"Unknown source: {source_id}",
        )

        source = sources[source_id]

        require(
            any(
                context.patient_id == patient_id
                and context.domain_id == domain_id
                for context in source.contexts
            ),
            f"Source context mismatch: {source_id}",
        )

        return source

    def get_activity(domain_id, activity_id):
        require(
            domain_id in activities
            and activity_id in activities[domain_id],
            f"Unknown activity: {activity_id}",
        )

        return activities[domain_id][activity_id]

    # Initial digital twin states.
    for state in states.values():
        require(
            state.domain_id in domains,
            f"Unknown domain: {state.domain_id}",
        )

        require(
            state.state_version == 1
            and state.last_transition_id is None,
            f"Invalid initial state: {state.patient_id}",
        )

        require(
            not state.clinical_relevant.observations,
            f"Unexpected initial observation: {state.patient_id}",
        )

        require(
            state.engagement.completed_activities == 0
            and state.engagement.engagement_points == 0
            and not state.engagement.participation_history,
            f"Unexpected initial engagement: {state.patient_id}",
        )

        for activity_id in (
            state.profile.preferred_activity_ids
            + state.profile.opted_out_activity_ids
        ):
            get_activity(state.domain_id, activity_id)

    # Registered source contexts.
    for source in sources.values():
        for context in source.contexts:
            get_state(
                context.patient_id,
                context.domain_id,
            )

    # Authorization references and issuer authority.
    for record in authorizations.values():
        scope = record.scope

        get_state(scope.patient_id, scope.domain_id)

        issuer = get_source(
            record.issuer_source_id,
            scope.patient_id,
            scope.domain_id,
        )

        subject = get_source(
            record.subject_source_id,
            scope.patient_id,
            scope.domain_id,
        )

        require(
            issuer.role == SourceRole.HEALTHCARE_AUTHORITY
            and SourceCapability.ISSUE_AUTHORIZATION
            in issuer.capabilities,
            f"Invalid authorization issuer: {record.authorization_id}",
        )

        require(
            scope.action in subject.allowed_actions,
            f"Authorization subject action mismatch: "
            f"{record.authorization_id}",
        )

        if scope.direction == Direction.OUTBOUND:
            get_activity(scope.domain_id, scope.activity_id)

        else:
            require(
                scope.evidence_id in evidence_records,
                f"Unknown authorization evidence: "
                f"{record.authorization_id}",
            )

    # Initial permission references.
    for state in states.values():
        for permission in state.clinical_relevant.permissions:
            require(
                permission.authorization_id in authorizations,
                f"Unknown permission authorization: "
                f"{permission.permission_id}",
            )

            authorization = authorizations[
                permission.authorization_id
            ]

            scope = authorization.scope

            require(
                scope.direction == Direction.OUTBOUND
                and scope.patient_id == state.patient_id
                and scope.domain_id == state.domain_id
                and scope.activity_id == permission.activity_id,
                f"Permission authorization scope mismatch: "
                f"{permission.permission_id}",
            )

            require(
                enum_value(permission.status)
                == enum_value(authorization.status),
                f"Permission authorization status mismatch: "
                f"{permission.permission_id}",
            )

    # Recommendation candidates.
    for candidate in candidates.values():
        state = get_state(
            candidate.patient_id,
            candidate.domain_id,
        )

        source = get_source(
            candidate.source_id,
            candidate.patient_id,
            candidate.domain_id,
        )

        require(
            source.role == SourceRole.PERSONALIZATION_SERVICE
            and SourceCapability.GENERATE_CANDIDATE
            in source.capabilities,
            f"Invalid candidate source: {candidate.candidate_id}",
        )

        activity = get_activity(
            candidate.domain_id,
            candidate.activity.activity_id,
        )

        require(
            candidate.activity.catalogue_version
            == domains[candidate.domain_id].catalogue_version,
            f"Candidate catalogue version mismatch: "
            f"{candidate.candidate_id}",
        )

        require(
            candidate.activity.message == activity.message,
            f"Candidate activity message mismatch: "
            f"{candidate.candidate_id}",
        )

        require(
            candidate.expected_state_version
            == state.state_version,
            f"Candidate state version mismatch: "
            f"{candidate.candidate_id}",
        )

        authorization_id = candidate.claims.authorization_id

        if authorization_id is not None:
            require(
                authorization_id in authorizations,
                f"Unknown candidate authorization: "
                f"{candidate.candidate_id}",
            )

            authorization = authorizations[authorization_id]
            scope = authorization.scope

            require(
                scope.direction == Direction.OUTBOUND
                and scope.patient_id == candidate.patient_id
                and scope.domain_id == candidate.domain_id
                and scope.activity_id == activity.activity_id
                and authorization.subject_source_id
                == candidate.source_id,
                f"Candidate authorization scope mismatch: "
                f"{candidate.candidate_id}",
            )

        # Deliberately do not evaluate whether the authorization
        # is active, expired, revoked, or absent.
        # That is a governance decision, not dataset validation.

    # Feedback event identity and source permissions.
    for event in events.values():
        get_state(event.patient_id, event.domain_id)

        source = get_source(
            event.source_id,
            event.patient_id,
            event.domain_id,
        )

        kind = FeedbackKind(enum_value(event.kind))

        require(
            SourceCapability.SUBMIT_FEEDBACK
            in source.capabilities,
            f"Invalid feedback source: {event.event_id}",
        )

        require(
            kind in source.allowed_feedback_kinds,
            f"Feedback kind not registered for source: "
            f"{event.event_id}",
        )

        definition = catalogues[event.domain_id][
            enum_value(kind)
        ]

        require(
            source.role in definition.allowed_source_roles,
            f"Feedback source role mismatch: {event.event_id}",
        )

        require(
            event.occurred_at <= event.received_at
            <= SIMULATION_TIME,
            f"Feedback timestamp mismatch: {event.event_id}",
        )

        recommendation_id = getattr(
            event.payload,
            "recommendation_id",
            None,
        )

        if recommendation_id is not None:
            require(
                recommendation_id in candidates,
                f"Unknown feedback recommendation: "
                f"{event.event_id}",
            )

            candidate = candidates[recommendation_id]

            require(
                candidate.patient_id == event.patient_id
                and candidate.domain_id == event.domain_id
                and candidate.activity.activity_id
                == event.payload.activity_id,
                f"Feedback recommendation mismatch: "
                f"{event.event_id}",
            )

    # Evidence-event binding.
    for evidence in evidence_records.values():
        require(
            evidence.event_id in events,
            f"Unknown evidence event: {evidence.evidence_id}",
        )

        event = events[evidence.event_id]

        require(
            evidence.patient_id == event.patient_id
            and evidence.domain_id == event.domain_id
            and evidence.source_id == event.source_id,
            f"Evidence event context mismatch: "
            f"{evidence.evidence_id}",
        )

        require(
            evidence.event_content_sha256
            == feedback_content_digest(event),
            f"Evidence event digest mismatch: "
            f"{evidence.evidence_id}",
        )

        require(
            event.claims.evidence_id == evidence.evidence_id,
            f"Evidence claim mismatch: {evidence.evidence_id}",
        )

        require(
            evidence.subject_reference_id
            == event.payload.observation_id,
            f"Evidence subject mismatch: {evidence.evidence_id}",
        )

        require(
            evidence.observed_at == event.occurred_at
            and evidence.observed_at <= evidence.recorded_at
            <= SIMULATION_TIME,
            f"Evidence timestamp mismatch: {evidence.evidence_id}",
        )

    # Independent verification-evidence binding.
    for verification in verification_records.values():
        require(
            verification.evidence_id in evidence_records,
            f"Unknown verification evidence: "
            f"{verification.verification_id}",
        )

        evidence = evidence_records[verification.evidence_id]

        verifier = get_source(
            verification.verifier_source_id,
            verification.patient_id,
            verification.domain_id,
        )

        require(
            verifier.role == SourceRole.VERIFICATION_SERVICE
            and SourceCapability.VERIFY_EVIDENCE
            in verifier.capabilities,
            f"Invalid verifier: {verification.verification_id}",
        )

        require(
            verification.patient_id == evidence.patient_id
            and verification.domain_id == evidence.domain_id
            and verification.source_id == evidence.source_id
            and verification.event_id == evidence.event_id,
            f"Verification context mismatch: "
            f"{verification.verification_id}",
        )

        require(
            verification.evidence_record_sha256
            == contract_digest(evidence),
            f"Verification evidence digest mismatch: "
            f"{verification.verification_id}",
        )

        require(
            events[evidence.event_id].claims.verification_id
            == verification.verification_id,
            f"Verification claim mismatch: "
            f"{verification.verification_id}",
        )

        require(
            evidence.recorded_at <= verification.assessed_at
            <= SIMULATION_TIME,
            f"Verification timestamp mismatch: "
            f"{verification.verification_id}",
        )

    # Proposed transition references and operation bindings.
    represented_events = set()

    for transition in transitions.values():
        require(
            transition.event_id in events,
            f"Unknown transition event: "
            f"{transition.transition_id}",
        )

        require(
            transition.event_id not in represented_events,
            f"Duplicate proposed transition for event: "
            f"{transition.event_id}",
        )

        represented_events.add(transition.event_id)

        event = events[transition.event_id]

        state = get_state(
            transition.patient_id,
            transition.domain_id,
        )

        require(
            transition.patient_id == event.patient_id
            and transition.domain_id == event.domain_id
            and transition.source_id == event.source_id,
            f"Transition event context mismatch: "
            f"{transition.transition_id}",
        )

        require(
            transition.expected_state_version
            == state.state_version,
            f"Transition state version mismatch: "
            f"{transition.transition_id}",
        )

        require(
            event.received_at <= transition.requested_at
            <= SIMULATION_TIME,
            f"Transition timestamp mismatch: "
            f"{transition.transition_id}",
        )

        source = sources[transition.source_id]

        definition = catalogues[event.domain_id][
            enum_value(event.kind)
        ]

        for operation in transition.operations:
            require(
                enum_value(operation.action) in {
                    enum_value(action)
                    for action in source.allowed_actions
                },
                f"Operation source action mismatch: "
                f"{transition.transition_id}",
            )

            require(
                any(
                    template.category
                    == operation.target.category
                    and template.attribute
                    == operation.target.attribute
                    and template.action == operation.action
                    and (
                        not template.resource_reference_required
                        or operation.target.resource_id is not None
                    )
                    for template in definition.allowed_operations
                ),
                f"Operation template mismatch: "
                f"{transition.transition_id}",
            )

            if (
                operation.target.category
                != StateCategory.CLINICAL_RELEVANT
            ):
                continue

            claims = operation.claims

            require(
                claims == event.claims,
                f"Restricted operation claim mismatch: "
                f"{transition.transition_id}",
            )

            require(
                claims.evidence_id in evidence_records
                and claims.verification_id in verification_records
                and claims.authorization_id in authorizations,
                f"Unknown restricted operation authority reference: "
                f"{transition.transition_id}",
            )

            evidence = evidence_records[claims.evidence_id]

            verification = verification_records[
                claims.verification_id
            ]

            authorization = authorizations[
                claims.authorization_id
            ]

            scope = authorization.scope

            require(
                evidence.event_id == event.event_id
                and verification.evidence_id
                == evidence.evidence_id,
                f"Restricted operation evidence mismatch: "
                f"{transition.transition_id}",
            )

            digest = transition_value_digest(operation.value)

            require(
                evidence.value_sha256 == digest,
                f"Evidence value digest mismatch: "
                f"{transition.transition_id}",
            )

            require(
                scope.direction == Direction.INBOUND
                and scope.patient_id == transition.patient_id
                and scope.domain_id == transition.domain_id
                and authorization.subject_source_id
                == transition.source_id
                and enum_value(scope.action)
                == enum_value(operation.action)
                and scope.target == operation.target
                and scope.evidence_id == evidence.evidence_id,
                f"Inbound authorization scope mismatch: "
                f"{transition.transition_id}",
            )

            require(
                scope.value_sha256 == digest,
                f"Inbound authorization value mismatch: "
                f"{transition.transition_id}",
            )

            require(
                isinstance(operation.value, ObservationValue)
                and operation.value.observation_id
                == event.payload.observation_id
                and operation.target.resource_id
                == event.payload.observation_id
                and operation.value.observed_at
                == event.occurred_at,
                f"Observation value mismatch: "
                f"{transition.transition_id}",
            )

        if enum_value(event.kind) == "ACTIVITY_COMPLETION":
            activity = get_activity(
                event.domain_id,
                event.payload.activity_id,
            )

            operations = {
                operation.target.attribute: operation
                for operation in transition.operations
            }

            require(
                len(transition.operations) == 3
                and set(operations) == {
                    "completed_activities",
                    "engagement_points",
                    "participation_history",
                },
                f"Incomplete engagement transition: "
                f"{transition.transition_id}",
            )

            require(
                operations["completed_activities"].value == 1,
                f"Invalid completion increment: "
                f"{transition.transition_id}",
            )

            require(
                operations["engagement_points"].value
                == activity.reward_points,
                f"Engagement reward mismatch: "
                f"{transition.transition_id}",
            )

            participation = operations[
                "participation_history"
            ]

            require(
                isinstance(
                    participation.value,
                    ParticipationValue,
                )
                and participation.value.activity_id
                == activity.activity_id
                and participation.target.resource_id
                == event.event_id
                and participation.value.recorded_at
                == event.occurred_at,
                f"Participation reference mismatch: "
                f"{transition.transition_id}",
            )

    require(
        represented_events == set(events),
        "Feedback events and proposed transitions do not match",
    )
