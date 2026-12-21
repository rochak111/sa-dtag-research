"""Synthetic source, evidence, verification and authorization contracts."""

import hashlib
import json

from enum import StrEnum
from typing import Annotated, Self

from pydantic import (
    Field,
    StringConstraints,
    TypeAdapter,
    model_validator,
)

from sa_dtag.schemas.common import (
    BaseContract,
    Direction,
    Identifier,
    StateVersion,
    UtcTimestamp,
)

from sa_dtag.schemas.requests import (
    StateTarget,
    TransitionValue,
)


SHA256Digest = Annotated[
    str,
    StringConstraints(
        strict=True,
        pattern=r"^[a-f0-9]{64}$",
    ),
]


class SourceRole(StrEnum):
    PATIENT = "PATIENT"
    SIMULATED_DEVICE = "SIMULATED_DEVICE"
    HEALTHCARE_AUTHORITY = "HEALTHCARE_AUTHORITY"
    PERSONALIZATION_SERVICE = "PERSONALIZATION_SERVICE"
    VERIFICATION_SERVICE = "VERIFICATION_SERVICE"


class SourceStatus(StrEnum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    REVOKED = "REVOKED"


class SourceCapability(StrEnum):
    GENERATE_CANDIDATE = "GENERATE_CANDIDATE"
    SUBMIT_FEEDBACK = "SUBMIT_FEEDBACK"
    ISSUE_AUTHORIZATION = "ISSUE_AUTHORIZATION"
    VERIFY_EVIDENCE = "VERIFY_EVIDENCE"


class FeedbackKind(StrEnum):
    ACTIVITY_COMPLETION = "ACTIVITY_COMPLETION"
    SELF_REPORTED_COMPLETION = "SELF_REPORTED_COMPLETION"
    OBSERVATION_REPORTED = "OBSERVATION_REPORTED"
    PERMISSION_CHANGE_REQUEST = "PERMISSION_CHANGE_REQUEST"
    RESTRICTION_CHANGE_REQUEST = "RESTRICTION_CHANGE_REQUEST"


class OperationAction(StrEnum):
    DELIVER_ACTIVITY = "DELIVER_ACTIVITY"
    SET = "SET"
    INCREMENT = "INCREMENT"
    APPEND = "APPEND"
    UPSERT = "UPSERT"


class SourceContext(BaseContract):
    """An explicit patient and healthcare-domain scope."""

    patient_id: Identifier
    domain_id: Identifier


class SourceRecord(BaseContract):
    """An independently maintained synthetic source registry record."""

    source_id: Identifier
    role: SourceRole
    status: SourceStatus

    contexts: Annotated[
        tuple[SourceContext, ...],
        Field(min_length=1),
    ]

    capabilities: Annotated[
        tuple[SourceCapability, ...],
        Field(min_length=1),
    ]

    allowed_feedback_kinds: tuple[FeedbackKind, ...] = ()
    allowed_actions: tuple[OperationAction, ...] = ()

    record_version: StateVersion
    registered_at: UtcTimestamp

    @model_validator(mode="after")
    def validate_scope_uniqueness(self) -> Self:

        contexts = [
            (item.patient_id, item.domain_id)
            for item in self.contexts
        ]

        if len(contexts) != len(set(contexts)):
            raise ValueError("Duplicate source contexts.")

        if len(self.capabilities) != len(set(self.capabilities)):
            raise ValueError("Duplicate source capabilities.")

        if len(self.allowed_feedback_kinds) != len(
            set(self.allowed_feedback_kinds)
        ):
            raise ValueError("Duplicate permitted feedback kinds.")

        if len(self.allowed_actions) != len(set(self.allowed_actions)):
            raise ValueError("Duplicate permitted actions.")

        return self


class EvidenceKind(StrEnum):
    PARTICIPATION_RECORD = "PARTICIPATION_RECORD"
    OBSERVATION_REFERENCE = "OBSERVATION_REFERENCE"
    PERMISSION_REFERENCE = "PERMISSION_REFERENCE"
    RESTRICTION_REFERENCE = "RESTRICTION_REFERENCE"


class EvidenceStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    WITHDRAWN = "WITHDRAWN"
    CONFLICTED = "CONFLICTED"


class EvidenceRecord(BaseContract):
    """Established evidence linked to a specific synthetic event."""

    evidence_id: Identifier
    kind: EvidenceKind
    status: EvidenceStatus

    source_id: Identifier
    event_id: Identifier
    patient_id: Identifier
    domain_id: Identifier

    subject_reference_id: Identifier

    event_content_sha256: SHA256Digest

    value_sha256: SHA256Digest | None = None

    observed_at: UtcTimestamp
    recorded_at: UtcTimestamp

    record_version: StateVersion


class VerificationStatus(StrEnum):
    VERIFIED = "VERIFIED"
    UNVERIFIED = "UNVERIFIED"
    INVALID = "INVALID"


class VerificationRecord(BaseContract):
    """Independent assessment of a particular evidence record."""

    verification_id: Identifier
    evidence_id: Identifier

    verifier_source_id: Identifier

    patient_id: Identifier
    domain_id: Identifier
    source_id: Identifier
    event_id: Identifier

    status: VerificationStatus

    evidence_record_sha256: SHA256Digest | None = None

    assessed_at: UtcTimestamp
    record_version: StateVersion

    @model_validator(mode="after")
    def validate_verified_evidence(self) -> Self:

        if (
            self.status == VerificationStatus.VERIFIED
            and self.evidence_record_sha256 is None
        ):
            raise ValueError(
                "Verified evidence requires an evidence record digest."
            )

        return self


class AuthorizationStatus(StrEnum):
    ACTIVE = "ACTIVE"
    REVOKED = "REVOKED"


class AuthorizationScope(BaseContract):
    """The declared scope of an authorization record."""

    direction: Direction

    patient_id: Identifier
    domain_id: Identifier

    action: OperationAction

    activity_id: Identifier | None = None

    target: StateTarget | None = None
    value_sha256: SHA256Digest | None = None
    evidence_id: Identifier | None = None

    @model_validator(mode="after")
    def validate_direction_scope(self) -> Self:

        if self.direction == Direction.OUTBOUND:

            if self.action != OperationAction.DELIVER_ACTIVITY:
                raise ValueError(
                    "Outbound authorization requires DELIVER_ACTIVITY."
                )

            if any(
                item is not None
                for item in (
                    self.target,
                    self.value_sha256,
                    self.evidence_id,
                )
            ):
                raise ValueError(
                    "Outbound scope cannot contain inbound state restrictions."
                )

        elif self.direction == Direction.INBOUND:

            if self.action == OperationAction.DELIVER_ACTIVITY:
                raise ValueError(
                    "Inbound authorization cannot authorize activity delivery."
                )

            if self.activity_id is not None:
                raise ValueError(
                    "Inbound scope must use the applicable state target."
                )

        return self


class AuthorizationRecord(BaseContract):
    """Time-limited and versioned synthetic authorization record."""

    authorization_id: Identifier

    issuer_source_id: Identifier
    subject_source_id: Identifier

    scope: AuthorizationScope

    status: AuthorizationStatus

    issued_at: UtcTimestamp
    valid_from: UtcTimestamp
    expires_at: UtcTimestamp

    revoked_at: UtcTimestamp | None = None

    record_version: StateVersion

    @model_validator(mode="after")
    def validate_authorization_metadata(self) -> Self:

        if self.issued_at > self.valid_from:
            raise ValueError(
                "Authorization cannot become valid before issuance."
            )

        if self.valid_from >= self.expires_at:
            raise ValueError(
                "Authorization expiry must follow its validity start."
            )

        if self.status == AuthorizationStatus.REVOKED:

            if self.revoked_at is None:
                raise ValueError(
                    "Revoked authorization requires a revocation timestamp."
                )

            if self.revoked_at < self.issued_at:
                raise ValueError(
                    "Revocation cannot precede authorization issuance."
                )

        elif self.revoked_at is not None:
            raise ValueError(
                "Active authorization cannot contain a revocation timestamp."
            )

        return self


def transition_value_digest(value: TransitionValue) -> str:
    """Hash an exact, validated proposed state-transition value."""

    adapter = TypeAdapter(TransitionValue)

    validated = adapter.validate_python(value)

    serialized = adapter.dump_python(
        validated,
        mode="json",
    )

    canonical_json = json.dumps(
        serialized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )

    return hashlib.sha256(
        canonical_json.encode("utf-8")
    ).hexdigest()
