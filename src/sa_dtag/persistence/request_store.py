"""Persistence repositories for incoming SA-DTAG requests."""

import sqlite3

from sa_dtag.persistence.records import (
    _ImmutableRecordRepository,
)

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    RecommendationCandidate,
    StateTransition,
    contract_digest,
    feedback_content_digest,
)


def candidate_metadata(record):

    return {
        "candidate_id": record.candidate_id,
        "patient_id": record.patient_id,
        "domain_id": record.domain_id,
        "source_id": record.source_id,
        "expected_state_version": (
            record.expected_state_version
        ),
        "request_sha256": contract_digest(record),
    }


def feedback_metadata(record):

    return {
        "source_id": record.source_id,
        "event_id": record.event_id,
        "patient_id": record.patient_id,
        "domain_id": record.domain_id,
        "event_content_sha256": (
            feedback_content_digest(record)
        ),
        "record_sha256": contract_digest(record),
    }


def transition_metadata(record):

    return {
        "transition_id": record.transition_id,
        "event_id": record.event_id,
        "source_id": record.source_id,
        "patient_id": record.patient_id,
        "domain_id": record.domain_id,
        "expected_state_version": (
            record.expected_state_version
        ),
        "request_sha256": contract_digest(record),
    }


class RequestStore:
    """
    Repository access point for schema-valid incoming requests.

    Persistence does not grant authorization or imply that an
    incoming request is acceptable to the governance engine.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
    ):

        self.candidates = _ImmutableRecordRepository(
            connection=connection,
            schema=RecommendationCandidate,
            record_types=(RecommendationCandidate,),
            table="recommendation_candidates",
            key_columns=("candidate_id",),
            payload_column="request_json",
            metadata_for=candidate_metadata,
        )

        self.feedback = _ImmutableRecordRepository(
            connection=connection,
            schema=FeedbackEvent,
            record_types=(FeedbackEvent,),
            table="feedback_events",
            key_columns=("source_id", "event_id"),
            payload_column="event_json",
            metadata_for=feedback_metadata,
            replay_digest=feedback_content_digest,
        )

        self.transitions = _ImmutableRecordRepository(
            connection=connection,
            schema=StateTransition,
            record_types=(StateTransition,),
            table="state_transition_requests",
            key_columns=("transition_id",),
            payload_column="request_json",
            metadata_for=transition_metadata,
        )
