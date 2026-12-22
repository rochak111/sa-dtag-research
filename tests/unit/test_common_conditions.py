from __future__ import annotations

import json

from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from sa_dtag.governance.conditions.common import (
    COMMON_CONDITION_KEYS,
    CommonConditionError,
    evaluate_common_condition,
)

from sa_dtag.governance.context import (
    GovernanceEvaluationContext,
    governance_evaluation_scope,
)

from sa_dtag.governance.policy_loader import (
    load_policy_set,
)

from sa_dtag.governance.registry_resolution import (
    RegistryResolutionError,
)

from sa_dtag.persistence.database import (
    connect_database,
    write_transaction,
)

from sa_dtag.persistence.migrations import (
    initialize_schema,
)

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.persistence.state_store import (
    DigitalTwinStateStore,
)

from sa_dtag.schemas.common import (
    Direction,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    PolicyDirection,
)

from sa_dtag.schemas.requests import (
    RecommendationCandidate,
    FeedbackEvent,
    StateTransition,
)

from sa_dtag.schemas.state import DigitalTwinState

from sa_dtag.simulation.configuration import (
    load_domain_configuration,
)


ROOT = Path(__file__).resolve().parents[2]

DATASET = (
    ROOT
    / "datasets"
    / "synthetic"
    / "generated"
    / "v1"
)

NOW = datetime(
    2026,
    1,
    1,
    12,
    0,
    0,
    tzinfo=timezone.utc,
)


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
def contexts(tmp_path):

    connection = connect_database(
        tmp_path / "common_conditions.sqlite3"
    )

    initialize_schema(connection)

    try:

        state = next(
            item

            for item in read_records(
                "initial_states.json",
                DigitalTwinState,
            )

            if item.profile.patient_id == "UC01-P001"
        )

        candidate = next(
            item

            for item in read_records(
                "recommendations.json",
                RecommendationCandidate,
            )

            if item.patient_id == "UC01-P001"
        )

        transition = next(
            item

            for item in read_records(
                "state_transitions.json",
                StateTransition,
            )

            if item.patient_id == "UC01-P001"
        )

        event = next(
            item

            for item in read_records(
                "feedback_events.json",
                FeedbackEvent,
            )

            if (
                item.source_id == transition.source_id

                and item.event_id == transition.event_id
            )
        )

        states = DigitalTwinStateStore(connection)

        states.initialize(state)

        requests = RequestStore(connection)

        requests.candidates.append(candidate)

        requests.feedback.append(event)

        requests.transitions.append(transition)

        configuration = load_domain_configuration(
            ROOT / "configs" / "domains" / "uc01.yaml",

            ROOT / "configs" / "domains"
            / "shared_feedback_v1.yaml",
        )

        result = {}

        with write_transaction(connection):

            with ExitStack() as stack:

                for variant in ExperimentalVariant:

                    policies = load_policy_set(
                        ROOT,
                        variant,
                    )

                    for direction, request in (
                        (Direction.OUTBOUND, candidate),
                        (Direction.INBOUND, transition),
                    ):

                        context = stack.enter_context(
                            governance_evaluation_scope(
                                connection,
                                request,
                                policies,
                                configuration,
                                NOW,
                            )
                        )

                        result[
                            (variant, direction)
                        ] = context

                yield result

    finally:

        connection.close()


def get_context(
    contexts,
    direction=Direction.OUTBOUND,
    variant=ExperimentalVariant.B1,
):

    return contexts[
        (variant, direction)
    ]


def get_rule(context, condition_key):

    return next(
        rule

        for rule in context.policy_set.rules

        if (
            rule.direction == PolicyDirection.COMMON

            and rule.condition_key == condition_key
        )
    )


def evaluate(context, condition_key):

    rule = get_rule(
        context,
        condition_key,
    )

    return evaluate_common_condition(
        context,
        rule,
    )


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
@pytest.mark.parametrize(
    "direction",
    list(Direction),
)
def test_all_common_conditions_satisfied(
    contexts,
    variant,
    direction,
):

    context = get_context(
        contexts,
        direction,
        variant,
    )

    assert len(COMMON_CONDITION_KEYS) == 4

    for condition_key in COMMON_CONDITION_KEYS:

        result = evaluate(
            context,
            condition_key,
        )

        assert result.truth == TruthValue.TRUE


def test_policy_rule_not_in_loaded_set(
    contexts,
):

    context = get_context(contexts)

    rule = get_rule(
        context,
        "active_policy_set_available",
    )

    changed = rule.model_copy(
        update={
            "reason_code": "UNREGISTERED-REASON",
        }
    )

    result = evaluate_common_condition(
        context,
        changed,
    )

    assert result.truth == TruthValue.FALSE


@pytest.mark.parametrize(
    "direction",
    list(Direction),
)
def test_missing_state_is_unknown(
    contexts,
    direction,
):

    context = get_context(
        contexts,
        direction,
    )

    altered = replace(
        context,
        state=None,
    )

    result = evaluate(
        altered,
        "request_context_consistent",
    )

    assert result.truth == TruthValue.UNKNOWN


def test_mismatched_state_patient(
    contexts,
):

    context = get_context(contexts)

    profile = context.state.profile.model_copy(
        update={
            "patient_id": "WRONG-PATIENT-001",
        }
    )

    state = context.state.model_copy(
        update={
            "profile": profile,
        }
    )

    altered = replace(
        context,
        state=state,
    )

    result = evaluate(
        altered,
        "request_context_consistent",
    )

    assert result.truth == TruthValue.FALSE


@pytest.mark.parametrize(
    "field",
    [
        "patient_id",
        "domain_id",
        "source_id",
    ],
)
def test_inconsistent_feedback_context(
    contexts,
    field,
):

    context = get_context(
        contexts,
        Direction.INBOUND,
    )

    event = context.event.model_copy(
        update={
            field: "MISMATCHED-IDENTITY-001",
        }
    )

    altered = replace(
        context,
        event=event,
    )

    result = evaluate(
        altered,
        "request_context_consistent",
    )

    assert result.truth == TruthValue.FALSE


def test_missing_feedback_event_is_unknown(
    contexts,
):

    context = get_context(
        contexts,
        Direction.INBOUND,
    )

    altered = replace(
        context,
        event=None,
    )

    result = evaluate(
        altered,
        "request_context_consistent",
    )

    assert result.truth == TruthValue.UNKNOWN


def test_explicit_context_conflict_precedes_uncertainty(
    contexts,
):

    context = get_context(
        contexts,
        Direction.INBOUND,
    )

    event = context.event.model_copy(
        update={
            "patient_id": "WRONG-PATIENT-001",
        }
    )

    altered = replace(
        context,
        state=None,
        event=event,
    )

    result = evaluate(
        altered,
        "request_context_consistent",
    )

    assert result.truth == TruthValue.FALSE


def test_version_mismatch_is_separately_evaluable(
    contexts,
):

    context = get_context(contexts)

    changed = context.request.model_copy(
        update={
            "expected_state_version": 99,
        }
    )

    altered = replace(
        context,
        request=changed,
    )

    result = evaluate(
        altered,
        "request_context_consistent",
    )

    assert result.truth == TruthValue.TRUE


def test_trace_requires_aware_timestamp(
    contexts,
):

    context = get_context(contexts)

    altered = replace(
        context,
        evaluated_at=NOW.replace(tzinfo=None),
    )

    result = evaluate(
        altered,
        "decision_trace_context_available",
    )

    assert result.truth == TruthValue.FALSE


def test_trace_does_not_trigger_registry_lookup(
    contexts,
):

    context = get_context(contexts)

    assert context.registries.bindings() == ()

    result = evaluate(
        context,
        "decision_trace_context_available",
    )

    assert result.truth == TruthValue.TRUE

    assert context.registries.bindings() == ()


def test_exact_binding_requires_inbound_event(
    contexts,
):

    context = get_context(
        contexts,
        Direction.INBOUND,
    )

    altered = replace(
        context,
        event=None,
    )

    result = evaluate(
        altered,
        "exact_request_binding_available",
    )

    assert result.truth == TruthValue.UNKNOWN


def test_altered_request_binding_rejected(
    contexts,
    monkeypatch,
):

    context = get_context(contexts)

    fields = context.request_binding_fields()

    fields["request_sha256"] = "0" * 64

    monkeypatch.setattr(
        GovernanceEvaluationContext,
        "request_binding_fields",
        lambda self: fields,
    )

    result = evaluate(
        context,
        "exact_request_binding_available",
    )

    assert result.truth == TruthValue.FALSE


def test_missing_binding_field_is_unknown(
    contexts,
    monkeypatch,
):

    context = get_context(contexts)

    fields = context.request_binding_fields()

    fields.pop("patient_id")

    monkeypatch.setattr(
        GovernanceEvaluationContext,
        "request_binding_fields",
        lambda self: fields,
    )

    result = evaluate(
        context,
        "exact_request_binding_available",
    )

    assert result.truth == TruthValue.UNKNOWN


def test_unknown_common_condition_rejected(
    contexts,
):

    context = get_context(contexts)

    rule = get_rule(
        context,
        "request_context_consistent",
    )

    changed = rule.model_copy(
        update={
            "condition_key": "unregistered_condition",
        }
    )

    with pytest.raises(
        CommonConditionError,
        match="Unregistered common condition",
    ):

        evaluate_common_condition(
            context,
            changed,
        )


def test_noncommon_rule_rejected(
    contexts,
):

    context = get_context(contexts)

    rule = next(
        rule

        for rule in context.policy_set.rules

        if rule.direction == PolicyDirection.OUTBOUND
    )

    with pytest.raises(
        CommonConditionError,
        match="not a common policy rule",
    ):

        evaluate_common_condition(
            context,
            rule,
        )


def test_closed_registry_scope_propagates_failure(
    contexts,
):

    context = get_context(contexts)

    context.registries.close()

    with pytest.raises(
        RegistryResolutionError,
    ):

        evaluate(
            context,
            "decision_trace_context_available",
        )
