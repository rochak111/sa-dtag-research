from __future__ import annotations

import json

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sa_dtag.governance.conditions.inbound_enhanced import (
    ENHANCED_INBOUND_CONDITION_KEYS,
    EnhancedInboundConditionError,
    evaluate_enhanced_inbound_condition,
)

from sa_dtag.governance.conditions.inbound_shared import (
    evaluate_shared_inbound_condition,
)

from sa_dtag.governance.context import governance_evaluation_scope

from sa_dtag.governance.policy_loader import load_policy_set

from sa_dtag.persistence.database import (
    connect_database,
    write_transaction,
)

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    EvidenceKind,
    EvidenceRecord,
    EvidenceStatus,
    SourceRecord,
    SourceStatus,
    VerificationRecord,
    VerificationStatus,
)

from sa_dtag.schemas.common import TruthValue

from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    RegistryKind,
)

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    StateTransition,
)

from sa_dtag.schemas.state import DigitalTwinState

from sa_dtag.simulation.configuration import load_domain_configuration


ROOT = Path(__file__).resolve().parents[2]

DATASET = ROOT / "datasets" / "synthetic" / "generated" / "v1"

NOW = datetime(
    2026, 1, 1, 12, 0, 0,
    tzinfo=timezone.utc,
)

OCCURRED = NOW - timedelta(minutes=10)


def read_records(filename, model):

    data = json.loads(
        (DATASET / filename).read_text(
            encoding="utf-8"
        )
    )

    return [
        model.model_validate(item)

        for item in data
    ]


@pytest.fixture
def environment(tmp_path):

    connection = connect_database(
        tmp_path / "enhanced_inbound.sqlite3"
    )

    initialize_schema(connection)

    try:

        registries = RegistryStore(connection)

        with write_transaction(connection):

            for filename, model, repository in (
                (
                    "sources.json",
                    SourceRecord,
                    registries.sources,
                ),
                (
                    "evidence.json",
                    EvidenceRecord,
                    registries.evidence,
                ),
                (
                    "verification.json",
                    VerificationRecord,
                    registries.verification,
                ),
                (
                    "authorizations.json",
                    AuthorizationRecord,
                    registries.authorizations,
                ),
            ):

                for record in read_records(
                    filename,
                    model,
                ):

                    repository.append_in_transaction(
                        record
                    )

        states = DigitalTwinStateStore(connection)

        for state in read_records(
            "initial_states.json",
            DigitalTwinState,
        ):

            states.initialize(state)

        events = read_records(
            "feedback_events.json",
            FeedbackEvent,
        )

        transitions = read_records(
            "state_transitions.json",
            StateTransition,
        )

        requests = RequestStore(connection)

        for event in events:

            requests.feedback.append(event)

        for transition in transitions:

            requests.transitions.append(transition)

        yield connection, transitions

    finally:

        connection.close()


@contextmanager
def evaluation(
    environment,
    domain="UC01",
    variant=ExperimentalVariant.P1,
    evaluated_at=NOW,
):

    connection, transitions = environment

    transition = next(
        item for item in transitions

        if item.event_id == f"{domain}-P001-EVT-OBS"
    )

    configuration = load_domain_configuration(
        ROOT / "configs" / "domains"
        / f"{domain.lower()}.yaml",

        ROOT / "configs" / "domains"
        / "shared_feedback_v1.yaml",
    )

    policies = load_policy_set(
        ROOT,
        variant,
    )

    with write_transaction(connection):

        with governance_evaluation_scope(
            connection,
            transition,
            policies,
            configuration,
            evaluated_at,
        ) as context:

            yield context


def get_rule(context, condition_key):

    return next(
        rule for rule in context.policy_set.rules

        if rule.condition_key == condition_key
    )


def evaluate(context, condition_key):

    return evaluate_enhanced_inbound_condition(
        context,

        get_rule(
            context,
            condition_key,
        ),
    )


def update_record(
    environment,
    repository_name,
    record_id,
    **updates,
):

    connection, _ = environment

    repository = getattr(
        RegistryStore(connection),
        repository_name,
    )

    current = repository.get_latest(
        record_id
    )

    updated = current.model_copy(
        update={
            **updates,

            "record_version":
                current.record_version + 1,
        }
    )

    repository.append(updated)

    return updated


def change_operation(context, **updates):

    operation = context.request.operations[0].model_copy(
        update=updates
    )

    transition = context.request.model_copy(
        update={
            "operations": (operation,),
        }
    )

    return replace(
        context,
        request=transition,
    )


def change_claim(
    context,
    field,
    value,
    origin="operation",
):

    if origin == "event":

        claims = context.event.claims.model_copy(
            update={field: value}
        )

        event = context.event.model_copy(
            update={"claims": claims}
        )

        return replace(
            context,
            event=event,
        )

    claims = context.request.operations[0].claims.model_copy(
        update={field: value}
    )

    return change_operation(
        context,
        claims=claims,
    )


@pytest.mark.parametrize(
    "domain",
    ["UC01", "UC02"],
)
def test_valid_enhanced_conditions(
    environment,
    domain,
):

    with evaluation(
        environment,
        domain=domain,
    ) as context:

        assert len(
            ENHANCED_INBOUND_CONDITION_KEYS
        ) == 6

        for key in ENHANCED_INBOUND_CONDITION_KEYS:

            expected = (
                TruthValue.FALSE

                if key == "verification_invalid_or_conflicting"

                else TruthValue.TRUE
            )

            assert evaluate(
                context,
                key,
            ).truth == expected

        assert {
            reference.registry

            for reference in context.registries.bindings()
        } == {
            RegistryKind.SOURCE,
            RegistryKind.EVIDENCE,
            RegistryKind.VERIFICATION,
            RegistryKind.AUTHORIZATION,
        }


def test_b1_cannot_dispatch_enhanced_condition(
    environment,
):

    p1 = load_policy_set(
        ROOT,
        ExperimentalVariant.P1,
    )

    rule = next(
        item for item in p1.rules

        if item.condition_key == "evidence_provenance_valid"
    )

    with evaluation(
        environment,
        variant=ExperimentalVariant.B1,
    ) as context:

        with pytest.raises(
            EnhancedInboundConditionError,
            match="P1-only",
        ):

            evaluate_enhanced_inbound_condition(
                context,
                rule,
            )


@pytest.mark.parametrize(
    "evidence_id",
    [
        None,
        "UNKNOWN-EVIDENCE-001",
    ],
)
def test_missing_evidence_resolution(
    environment,
    evidence_id,
):

    with evaluation(environment) as context:

        altered = change_claim(
            context,
            "evidence_id",
            evidence_id,
        )

        assert evaluate(
            altered,
            "evidence_provenance_valid",
        ).truth == TruthValue.UNKNOWN


@pytest.mark.parametrize(
    "field, value",
    [
        ("status", EvidenceStatus.WITHDRAWN),

        ("kind", EvidenceKind.PERMISSION_REFERENCE),

        ("source_id", "UC01-P001-PATIENT"),

        ("event_id", "UC01-P001-EVT-COMPLETION"),

        ("patient_id", "UC01-P002"),

        ("domain_id", "UC02"),

        (
            "subject_reference_id",
            "DIFFERENT-OBSERVATION-001",
        ),

        ("event_content_sha256", "0" * 64),

        ("value_sha256", "0" * 64),
    ],
)
def test_evidence_provenance_contradictions(
    environment,
    field,
    value,
):

    update_record(
        environment,
        "evidence",
        "UC01-P001-EVD-001",
        **{field: value},
    )

    with evaluation(environment) as context:

        result = evaluate(
            context,
            "evidence_provenance_valid",
        )

        assert result.truth == TruthValue.FALSE

        assert len(result.supporting_refs) == 1

        assert (
            result.supporting_refs[0].record_version
            == 2
        )


def test_missing_evidence_value_digest(
    environment,
):

    update_record(
        environment,
        "evidence",
        "UC01-P001-EVD-001",
        value_sha256=None,
    )

    with evaluation(environment) as context:

        assert evaluate(
            context,
            "evidence_provenance_valid",
        ).truth == TruthValue.UNKNOWN


def test_conflicting_evidence_prohibition(
    environment,
):

    update_record(
        environment,
        "evidence",
        "UC01-P001-EVD-001",
        status=EvidenceStatus.CONFLICTED,
    )

    with evaluation(environment) as context:

        assert evaluate(
            context,
            "verification_invalid_or_conflicting",
        ).truth == TruthValue.TRUE


@pytest.mark.parametrize(
    "status, expected_prohibition",
    [
        (
            VerificationStatus.INVALID,

            TruthValue.TRUE,
        ),
        (
            VerificationStatus.UNVERIFIED,

            TruthValue.FALSE,
        ),
    ],
)
def test_verification_statuses(
    environment,
    status,
    expected_prohibition,
):

    update_record(
        environment,
        "verification",
        "UC01-P001-VER-001",
        status=status,
    )

    with evaluation(environment) as context:

        assert evaluate(
            context,
            "verification_invalid_or_conflicting",
        ).truth == expected_prohibition

        assert evaluate(
            context,
            "verification_context_valid",
        ).truth == TruthValue.FALSE


@pytest.mark.parametrize(
    "verification_id",
    [
        None,

        "UNKNOWN-VERIFICATION-001",
    ],
)
def test_missing_verification_resolution(
    environment,
    verification_id,
):

    with evaluation(environment) as context:

        altered = change_claim(
            context,
            "verification_id",
            verification_id,
        )

        for key in (
            "verification_invalid_or_conflicting",
            "verification_context_valid",
        ):

            assert evaluate(
                altered,
                key,
            ).truth == TruthValue.UNKNOWN


@pytest.mark.parametrize(
    "field, value",
    [
        (
            "evidence_id",
            "UC02-P001-EVD-001",
        ),

        ("patient_id", "UC01-P002"),

        ("domain_id", "UC02"),

        (
            "source_id",
            "UC01-P001-PATIENT",
        ),

        (
            "event_id",
            "UC01-P001-EVT-COMPLETION",
        ),

        (
            "evidence_record_sha256",
            "0" * 64,
        ),
    ],
)
def test_verification_context_mismatch(
    environment,
    field,
    value,
):

    update_record(
        environment,
        "verification",
        "UC01-P001-VER-001",
        **{field: value},
    )

    with evaluation(environment) as context:

        assert evaluate(
            context,
            "verification_context_valid",
        ).truth == TruthValue.FALSE


@pytest.mark.parametrize(
    "verifier_id, expected",
    [
        (
            "UNKNOWN-VERIFIER-001",
            TruthValue.UNKNOWN,
        ),

        (
            "UC01-AUTHORITY",
            TruthValue.FALSE,
        ),
    ],
)
def test_verifier_source_resolution(
    environment,
    verifier_id,
    expected,
):

    update_record(
        environment,
        "verification",
        "UC01-P001-VER-001",
        verifier_source_id=verifier_id,
    )

    with evaluation(environment) as context:

        assert evaluate(
            context,
            "verification_context_valid",
        ).truth == expected


def test_inactive_verification_service(
    environment,
):

    update_record(
        environment,
        "sources",
        "UC01-VERIFIER",
        status=SourceStatus.INACTIVE,
    )

    with evaluation(environment) as context:

        result = evaluate(
            context,
            "verification_context_valid",
        )

        assert result.truth == TruthValue.FALSE

        assert len(result.supporting_refs) == 3


@pytest.mark.parametrize(
    "age, expected",
    [
        (-1, TruthValue.FALSE),

        (600, TruthValue.TRUE),

        (3599, TruthValue.TRUE),

        (3600, TruthValue.FALSE),
    ],
)
def test_feedback_freshness_boundaries(
    environment,
    age,
    expected,
):

    with evaluation(
        environment,

        evaluated_at=(
            OCCURRED + timedelta(seconds=age)
        ),
    ) as context:

        assert evaluate(
            context,
            "feedback_evidence_fresh",
        ).truth == expected


@pytest.mark.parametrize(
    "record_type, field, timestamp",
    [
        (
            "evidence",
            "observed_at",
            OCCURRED - timedelta(seconds=1),
        ),

        (
            "evidence",
            "recorded_at",
            OCCURRED - timedelta(seconds=1),
        ),

        (
            "verification",
            "assessed_at",
            NOW - timedelta(minutes=5),
        ),

        (
            "verification",
            "assessed_at",
            NOW + timedelta(seconds=1),
        ),
    ],
)
def test_invalid_evidence_temporal_order(
    environment,
    record_type,
    field,
    timestamp,
):

    record_id = (
        "UC01-P001-EVD-001"

        if record_type == "evidence"

        else "UC01-P001-VER-001"
    )

    update_record(
        environment,
        record_type,
        record_id,
        **{field: timestamp},
    )

    with evaluation(environment) as context:

        assert evaluate(
            context,
            "feedback_evidence_fresh",
        ).truth == TruthValue.FALSE


def test_missing_evidence_temporal_context(
    environment,
):

    with evaluation(environment) as context:

        altered = change_claim(
            context,
            "evidence_id",
            None,
        )

        assert evaluate(
            altered,
            "feedback_evidence_fresh",
        ).truth == TruthValue.UNKNOWN


@pytest.mark.parametrize(
    "field, missing, expected",
    [
        (
            "target",
            False,
            TruthValue.FALSE,
        ),

        (
            "value_sha256",
            False,
            TruthValue.FALSE,
        ),

        (
            "evidence_id",
            False,
            TruthValue.FALSE,
        ),

        (
            "target",
            True,
            TruthValue.UNKNOWN,
        ),

        (
            "value_sha256",
            True,
            TruthValue.UNKNOWN,
        ),

        (
            "evidence_id",
            True,
            TruthValue.UNKNOWN,
        ),
    ],
)
def test_exact_authorization_scope(
    environment,
    field,
    missing,
    expected,
):

    connection, _ = environment

    authorization = RegistryStore(
        connection
    ).authorizations.get_latest(
        "UC01-P001-AUTH-IN"
    )

    if missing:

        value = None

    elif field == "target":

        value = authorization.scope.target.model_copy(
            update={
                "resource_id":
                    "DIFFERENT-OBSERVATION-001",
            }
        )

    elif field == "value_sha256":

        value = "0" * 64

    else:

        value = "UC02-P001-EVD-001"

    scope = authorization.scope.model_copy(
        update={
            field: value,
        }
    )

    update_record(
        environment,
        "authorizations",
        "UC01-P001-AUTH-IN",
        scope=scope,
    )

    with evaluation(environment) as context:

        assert evaluate(
            context,
            "exact_authorization_scope_valid",
        ).truth == expected


def test_basic_authorization_and_exact_scope_distinction(
    environment,
):

    with evaluation(environment) as context:

        operation = context.request.operations[0]

        target = operation.target.model_copy(
            update={
                "resource_id":
                    "DIFFERENT-OBSERVATION-001",
            }
        )

        value = operation.value.model_copy(
            update={
                "observation_id":
                    "DIFFERENT-OBSERVATION-001",
            }
        )

        altered = change_operation(
            context,
            target=target,
            value=value,
        )

        shared_rule = get_rule(
            context,
            "basic_authorization_valid",
        )

        shared = evaluate_shared_inbound_condition(
            altered,
            shared_rule,
        )

        enhanced = evaluate(
            altered,
            "exact_authorization_scope_valid",
        )

        assert shared.truth == TruthValue.TRUE

        assert enhanced.truth == TruthValue.FALSE


@pytest.mark.parametrize(
    "authorization_id",
    [
        None,

        "UNKNOWN-AUTHORIZATION-001",
    ],
)
def test_missing_exact_authorization_scope(
    environment,
    authorization_id,
):

    with evaluation(environment) as context:

        altered = change_claim(
            context,
            "authorization_id",
            authorization_id,
        )

        assert evaluate(
            altered,
            "exact_authorization_scope_valid",
        ).truth == TruthValue.UNKNOWN


@pytest.mark.parametrize(
    "origin",
    ["event", "operation"],
)
@pytest.mark.parametrize(
    "field",
    [
        "evidence_id",
        "verification_id",
        "authorization_id",
    ],
)
def test_missing_enhanced_claims(
    environment,
    origin,
    field,
):

    with evaluation(environment) as context:

        altered = change_claim(
            context,
            field,
            None,
            origin=origin,
        )

        assert evaluate(
            altered,
            "enhanced_feedback_information_complete",
        ).truth == TruthValue.FALSE

        assert context.registries.bindings() == ()


def test_inconsistent_enhanced_claims(
    environment,
):

    with evaluation(environment) as context:

        altered = change_claim(
            context,
            "evidence_id",
            "DIFFERENT-EVIDENCE-001",
        )

        assert evaluate(
            altered,
            "enhanced_feedback_information_complete",
        ).truth == TruthValue.FALSE


def test_enhanced_rule_inventory_is_p1_only():

    b1 = load_policy_set(
        ROOT,
        ExperimentalVariant.B1,
    )

    p1 = load_policy_set(
        ROOT,
        ExperimentalVariant.P1,
    )

    b1_keys = {
        rule.condition_key
        for rule in b1.rules
    }

    p1_keys = {
        rule.condition_key
        for rule in p1.rules
    }

    assert not (
        b1_keys & ENHANCED_INBOUND_CONDITION_KEYS
    )

    assert (
        p1_keys - b1_keys
        == ENHANCED_INBOUND_CONDITION_KEYS
    )

    assert len(
        ENHANCED_INBOUND_CONDITION_KEYS
    ) == 6


def test_unknown_enhanced_condition_rejected(
    environment,
):

    with evaluation(environment) as context:

        rule = get_rule(
            context,
            "evidence_provenance_valid",
        )

        altered = rule.model_copy(
            update={
                "condition_key": "unknown_condition",
            }
        )

        with pytest.raises(
            EnhancedInboundConditionError,
            match="Unregistered enhanced inbound condition",
        ):

            evaluate_enhanced_inbound_condition(
                context,
                altered,
            )
