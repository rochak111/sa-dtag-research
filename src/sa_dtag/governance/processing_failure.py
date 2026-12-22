"""Structured and independently persisted governance processing failures."""

from __future__ import annotations

import hashlib
import json

from dataclasses import dataclass

from pydantic import TypeAdapter

from sa_dtag.governance.registry_resolution import (
    RegistryResolutionError,
)

from sa_dtag.persistence.database import write_transaction

from sa_dtag.persistence.execution_store import AuditStore

from sa_dtag.persistence.registries import RegistryIntegrityError

from sa_dtag.schemas.common import (
    Direction,
    UtcTimestamp,
)

from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    FailureStage,
    GovernanceProcessingFailure,
)

from sa_dtag.schemas.requests import (
    RecommendationCandidate,
    StateTransition,
    contract_digest,
)


@dataclass(slots=True)
class RegistrationProgress:

    stage: FailureStage = FailureStage.INGESTION


class DecisionFailureAuditError(RuntimeError):
    """Both governance processing and its failure auditing failed."""

    def __init__(
        self,
        processing_error: Exception,
        audit_error: Exception,
    ):

        super().__init__(
            "Governance processing failed and its failure "
            "audit could not be safely persisted."
        )

        self.processing_error = processing_error

        self.audit_error = audit_error


REASON_CODES = {
    FailureStage.INGESTION:
        "REQUEST_CONTEXT_FAILURE",

    FailureStage.REGISTRY_RESOLUTION:
        "REGISTRY_RESOLUTION_FAILURE",

    FailureStage.POLICY_RESOLUTION:
        "POLICY_CONFIGURATION_FAILURE",

    FailureStage.GOVERNANCE_EVALUATION:
        "GOVERNANCE_EVALUATION_FAILURE",

    FailureStage.DECISION_PERSISTENCE:
        "DECISION_PERSISTENCE_FAILURE",
}


def classify_failure_stage(
    stage: FailureStage,
    error: Exception,
) -> FailureStage:

    if stage != FailureStage.GOVERNANCE_EVALUATION:

        return stage

    current = error

    visited = set()

    while current is not None:

        if id(current) in visited:

            break

        visited.add(id(current))

        if isinstance(
            current,
            (
                RegistryResolutionError,
                RegistryIntegrityError,
            ),
        ):

            return FailureStage.REGISTRY_RESOLUTION

        current = (
            current.__cause__
            or current.__context__
        )

    return stage


def persist_processing_failure(
    connection,
    request,
    variant,
    evaluated_at,
    stage,
    error,
) -> str:
    """
    Persist a failure after rollback of the original transaction.

    The stored audit uses stable machine-readable reason codes,
    not raw exception messages.
    """

    if connection.in_transaction:

        raise RuntimeError(
            "Original transaction must be closed before "
            "failure auditing."
        )

    occurred_at = TypeAdapter(
        UtcTimestamp
    ).validate_python(
        evaluated_at
    )

    direction = None

    request_id = None

    request_sha256 = None

    if isinstance(
        request,
        RecommendationCandidate,
    ):

        direction = Direction.OUTBOUND

        request_id = request.candidate_id

        request_sha256 = contract_digest(request)

    elif isinstance(
        request,
        StateTransition,
    ):

        direction = Direction.INBOUND

        request_id = request.transition_id

        request_sha256 = contract_digest(request)

    actual_stage = classify_failure_stage(
        stage,
        error,
    )

    failure = GovernanceProcessingFailure(
        stage=actual_stage,

        direction=direction,

        request_id=request_id,

        reason_code=REASON_CODES[actual_stage],

        occurred_at=occurred_at,
    )

    identity_content = {
        "failure": failure.model_dump(mode="json"),

        "variant": (
            variant.value

            if isinstance(variant, ExperimentalVariant)

            else None
        ),

        "request_sha256": request_sha256,
    }

    canonical = json.dumps(
        identity_content,

        sort_keys=True,

        separators=(",", ":"),

        ensure_ascii=False,

        allow_nan=False,
    )

    audit_id = "FAIL-" + hashlib.sha256(
        canonical.encode("utf-8")
    ).hexdigest()

    audits = AuditStore(connection)

    with write_transaction(connection):

        audits.record_processing_failure_in_transaction(
            audit_id,
            failure,
        )

        persisted = audits.get(
            audit_id
        )

        if (
            persisted is None

            or persisted.details != failure

            or persisted.decision_id is not None

            or persisted.execution_id is not None
        ):

            raise RuntimeError(
                "Processing failure audit verification failed."
            )

    return audit_id
