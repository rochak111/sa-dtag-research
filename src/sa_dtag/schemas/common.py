"""Shared schema primitives for the SA-DTAG research prototype."""

from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
)


class BaseContract(BaseModel):
    """Base validation contract for SA-DTAG records."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )


Identifier = Annotated[
    str,
    StringConstraints(
        strict=True,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$",
    ),
]


StateVersion = Annotated[
    int,
    Field(strict=True, ge=1),
]


def parse_timestamp(value):
    """Accept an explicit ISO timestamp or datetime object."""

    if isinstance(value, datetime):
        return value

    if isinstance(value, str) and "T" in value:
        return datetime.fromisoformat(value)

    raise ValueError(
        "Timestamp must be an ISO datetime with timezone information."
    )


def normalize_utc(value: datetime) -> datetime:
    """Normalize a timezone-aware timestamp to UTC."""

    return value.astimezone(timezone.utc)


UtcTimestamp = Annotated[
    AwareDatetime,
    BeforeValidator(parse_timestamp),
    AfterValidator(normalize_utc),
]


class Direction(StrEnum):
    OUTBOUND = "OUTBOUND"
    INBOUND = "INBOUND"


class StateCategory(StrEnum):
    PROFILE = "PROFILE"
    ENGAGEMENT = "ENGAGEMENT"
    CLINICAL_RELEVANT = "CLINICAL_RELEVANT"


class TruthValue(StrEnum):
    TRUE = "TRUE"
    FALSE = "FALSE"
    UNKNOWN = "UNKNOWN"


class PolicyEffect(StrEnum):
    PERMIT = "PERMIT"
    PROHIBIT = "PROHIBIT"
    REQUIRE = "REQUIRE"


class OutboundDecision(StrEnum):
    APPROVE = "APPROVE"
    DEFER = "DEFER"
    REJECT = "REJECT"


class InboundDecision(StrEnum):
    AUTHORIZE_UPDATE = "AUTHORIZE_UPDATE"
    QUARANTINE = "QUARANTINE"
    DEFER = "DEFER"
    REJECT = "REJECT"
