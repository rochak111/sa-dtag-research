from datetime import datetime, timezone

import pytest
from pydantic import TypeAdapter, ValidationError

from sa_dtag.schemas.common import (
    BaseContract,
    Identifier,
    InboundDecision,
    OutboundDecision,
    StateVersion,
    TruthValue,
    UtcTimestamp,
)


def test_valid_identifier():
    adapter = TypeAdapter(Identifier)

    assert adapter.validate_python("UC01-P001") == "UC01-P001"


def test_invalid_identifier():
    adapter = TypeAdapter(Identifier)

    with pytest.raises(ValidationError):
        adapter.validate_python("invalid identifier")


def test_state_version():
    adapter = TypeAdapter(StateVersion)

    assert adapter.validate_python(1) == 1

    with pytest.raises(ValidationError):
        adapter.validate_python(0)

    with pytest.raises(ValidationError):
        adapter.validate_python("1")


def test_timestamp_normalization():
    adapter = TypeAdapter(UtcTimestamp)

    result = adapter.validate_python(
        "2026-12-21T17:00:00+05:45"
    )

    assert result == datetime(
        2026, 12, 21, 11, 15, tzinfo=timezone.utc
    )


def test_naive_timestamp_rejected():
    adapter = TypeAdapter(UtcTimestamp)

    with pytest.raises(ValidationError):
        adapter.validate_python(
            "2026-12-21T17:00:00"
        )


def test_timestamp_requires_explicit_datetime():
    adapter = TypeAdapter(UtcTimestamp)

    with pytest.raises(ValidationError):
        adapter.validate_python(1234567890)


def test_unexpected_fields_rejected():
    class ExampleRecord(BaseContract):
        identifier: Identifier

    with pytest.raises(ValidationError):
        ExampleRecord(
            identifier="P001",
            unexpected_field="invalid",
        )


def test_outbound_decision_values():
    assert {item.value for item in OutboundDecision} == {
        "APPROVE",
        "DEFER",
        "REJECT",
    }


def test_inbound_decision_values():
    assert {item.value for item in InboundDecision} == {
        "AUTHORIZE_UPDATE",
        "QUARANTINE",
        "DEFER",
        "REJECT",
    }


def test_truth_values():
    assert {item.value for item in TruthValue} == {
        "TRUE",
        "FALSE",
        "UNKNOWN",
    }
