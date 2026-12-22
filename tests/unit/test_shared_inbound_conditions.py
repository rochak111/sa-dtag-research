from __future__ import annotations

import json

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from sa_dtag.governance.conditions.inbound_shared import (
    SHARED_INBOUND_CONDITION_KEYS,
    SHARED_INBOUND_APPLICABILITY_KEYS,
    SharedInboundConditionError,
    evaluate_shared_inbound_condition,
    evaluate_shared_inbound_applicability,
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
    EvidenceRecord,
    SourceRecord,
    SourceStatus,
    VerificationRecord,
)

from sa_dtag.schemas.common import (
    StateCategory,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    PolicyDirection,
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
        tmp_path / "shared_inbound.sqlite3"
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
    suffix="OBS",
    variant=ExperimentalVariant.B1,
    evaluated_at=NOW,
):

    connection, transitions = environment

    transition = next(
        item for item in transitions

        if item.event_id
        == f"{domain}-P001-EVT-{suffix}"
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

        if rule.direction == PolicyDirection.INBOUND

        and rule.condition_key == condition_key
    )


def evaluate(context, condition_key):

    return evaluate_shared_inbound_condition(
        context,
        get_rule(
            context,
            condition_key,
        ),
    )


def change_operation(context, index=0, **updates):

    operations = list(
        context.request.operations
    )

    operations[index] = operations[index].model_copy(
        update=updates
    )

    transition = context.request.model_copy(
        update={
            "operations": tuple(operations),
        }
    )

    return replace(
        context,
        request=transition,
    )


def change_claim(context, field, value):

    operation = context.request.operations[0]

    claims = operation.claims.model_copy(
        update={field: value}
    )

    return change_operation(
        context,
        claims=claims,
    )


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
@pytest.mark.parametrize(
    "domain",
    ["UC01", "UC02"],
)
@pytest.mark.parametrize(
    "suffix",
    ["COMPLETION", "OBS"],
)
def test_valid_shared_inbound_conditions(
    environment,
    variant,
    domain,
    suffix,
):

    with evaluation(
        environment,
        domain=domain,
        suffix=suffix,
        variant=variant,
    ) as context:

        expected_restricted = (
            TruthValue.TRUE
            if suffix == "OBS"
            else TruthValue.FALSE
        )

        authorization_rule = get_rule(
            context,
            "basic_authorization_valid",
        )

        assert evaluate_shared_inbound_applicability(
            context,
            authorization_rule,
        ).truth == expected_restricted

        for key in SHARED_INBOUND_CONDITION_KEYS:

            if (
                key == "basic_authorization_valid"

                and suffix == "COMPLETION"
            ):

                continue

            expected = (
                TruthValue.FALSE

                if key == "state_separation_violated"

                else TruthValue.TRUE
            )

            assert evaluate(
                context,
                key,
            ).truth == expected

        # Shared conditions must not retrieve evidence
        # or verification records.

        kinds = {
            reference.registry

            for reference in context.registries.bindings()
        }

        expected_kinds = {RegistryKind.SOURCE}

        if suffix == "OBS":

            expected_kinds.add(
                RegistryKind.AUTHORIZATION
            )

        assert kinds == expected_kinds


@pytest.mark.parametrize(
    "defect",
    ["reward", "count", "history", "missing_operation"],
)
def test_invalid_engagement_bundle(
    environment,
    defect,
):

    with evaluation(
        environment,
        suffix="COMPLETION",
    ) as context:

        if defect == "reward":

            altered = change_operation(
                context,
                index=1,
                value=999,
            )

        elif defect == "count":

            altered = change_operation(
                context,
                index=0,
                value=2,
            )

        elif defect == "history":

            operation = context.request.operations[2]

            value = operation.value.model_copy(
                update={
                    "activity_id": "UC01-QUIZ-001",
                }
            )

            altered = change_operation(
                context,
                index=2,
                value=value,
            )

        else:

            transition = context.request.model_copy(
                update={
                    "operations":
                        context.request.operations[:2],
                }
            )

            altered = replace(
                context,
                request=transition,
            )

        assert evaluate(
            altered,
            "transition_eligible",
        ).truth == TruthValue.FALSE


@pytest.mark.parametrize(
    "suffix, category",
    [
        ("COMPLETION", StateCategory.CLINICAL_RELEVANT),
        ("OBS", StateCategory.ENGAGEMENT),
        ("OBS", StateCategory.PROFILE),
    ],
)
def test_state_separation_violations(
    environment,
    suffix,
    category,
):

    with evaluation(
        environment,
        suffix=suffix,
    ) as context:

        operation = context.request.operations[0]

        target = operation.target.model_copy(
            update={"category": category}
        )

        altered = change_operation(
            context,
            target=target,
        )

        assert evaluate(
            altered,
            "state_separation_violated",
        ).truth == TruthValue.TRUE


def test_missing_state_preserves_uncertainty(
    environment,
):

    with evaluation(environment) as context:

        altered = replace(
            context,
            state=None,
        )

        assert evaluate(
            altered,
            "transition_eligible",
        ).truth == TruthValue.UNKNOWN

        assert evaluate(
            altered,
            "state_version_matches",
        ).truth == TruthValue.UNKNOWN


@pytest.mark.parametrize(
    "defect",
    ["observation_id", "observed_at", "resource_id"],
)
def test_observation_event_mismatch(
    environment,
    defect,
):

    with evaluation(environment) as context:

        operation = context.request.operations[0]

        if defect == "resource_id":

            target = operation.target.model_copy(
                update={
                    "resource_id": "WRONG-OBSERVATION-001",
                }
            )

            altered = change_operation(
                context,
                target=target,
            )

        else:

            updates = {
                "observation_id":
                    "WRONG-OBSERVATION-001",

                "observed_at":
                    NOW - timedelta(minutes=1),
            }

            value = operation.value.model_copy(
                update={
                    defect: updates[defect],
                }
            )

            altered = change_operation(
                context,
                value=value,
            )

        assert evaluate(
            altered,
            "transition_eligible",
        ).truth == TruthValue.FALSE


@pytest.mark.parametrize(
    "kind",
    [
        "PERMISSION_CHANGE_REQUEST",
        "RESTRICTION_CHANGE_REQUEST",
    ],
)
@pytest.mark.parametrize(
    "valid",
    [True, False],
)
def test_permission_and_restriction_structure(
    environment,
    kind,
    valid,
):

    with evaluation(environment) as context:

        event_data = context.event.model_dump(
            mode="json"
        )

        transition_data = context.request.model_dump(
            mode="json"
        )

        event_data["source_id"] = "UC01-AUTHORITY"

        transition_data["source_id"] = "UC01-AUTHORITY"

        operation = transition_data["operations"][0]

        operation["action"] = "UPSERT"

        if kind == "PERMISSION_CHANGE_REQUEST":

            event_data["payload"] = {
                "kind": kind,

                "permission_id": "UC01-P001-PERM-001",

                "activity_id": "UC01-REM-001",

                "requested_status": "REVOKED",
            }

            operation["target"] = {
                "category": "CLINICAL_RELEVANT",

                "attribute": "permissions",

                "resource_id": "UC01-P001-PERM-001",
            }

            operation["value"] = {
                "kind": "PERMISSION_REFERENCE",

                "permission_id": "UC01-P001-PERM-001",

                "activity_id": "UC01-REM-001",

                "status": (
                    "REVOKED" if valid else "ACTIVE"
                ),
            }

        else:

            event_data["payload"] = {
                "kind": kind,

                "restriction_id": "TEST-RESTRICTION-001",
            }

            operation["target"] = {
                "category": "CLINICAL_RELEVANT",

                "attribute": "restrictions",

                "resource_id": "TEST-RESTRICTION-001",
            }

            operation["value"] = {
                "kind": "RESTRICTION_REFERENCE",

                "restriction_id": (
                    "TEST-RESTRICTION-001"

                    if valid

                    else "WRONG-RESTRICTION-001"
                ),
            }

        event = FeedbackEvent.model_validate(
            event_data
        )

        transition = StateTransition.model_validate(
            transition_data
        )

        altered = replace(
            context,
            request=transition,
            event=event,
        )

        assert evaluate(
            altered,
            "transition_eligible",
        ).truth == (
            TruthValue.TRUE if valid else TruthValue.FALSE
        )


@pytest.mark.parametrize(
    "updates, expected",
    [
        (
            {"source_id": "UNKNOWN-SOURCE-001"},
            TruthValue.UNKNOWN,
        ),
        (
            {"source_id": "UC01-PERSONALIZER"},
            TruthValue.FALSE,
        ),
        (
            {"patient_id": "UNKNOWN-PATIENT-001"},
            TruthValue.FALSE,
        ),
    ],
)
def test_source_validity_failures(
    environment,
    updates,
    expected,
):

    with evaluation(environment) as context:

        transition = context.request.model_copy(
            update=updates
        )

        altered = replace(
            context,
            request=transition,
        )

        assert evaluate(
            altered,
            "inbound_source_valid",
        ).truth == expected


def test_inactive_feedback_source(
    environment,
):

    connection, _ = environment

    registries = RegistryStore(connection)

    source = registries.sources.get_latest(
        "UC01-P001-DEVICE"
    )

    inactive = source.model_copy(
        update={
            "status": SourceStatus.INACTIVE,

            "record_version":
                source.record_version + 1,
        }
    )

    registries.sources.append(inactive)

    with evaluation(environment) as context:

        assert evaluate(
            context,
            "inbound_source_valid",
        ).truth == TruthValue.FALSE


def test_basic_authorization_registry_bindings(
    environment,
):

    with evaluation(environment) as context:

        result = evaluate(
            context,
            "basic_authorization_valid",
        )

        assert result.truth == TruthValue.TRUE

        assert {
            (
                reference.registry,
                reference.record_id,
            )

            for reference in result.supporting_refs
        } == {
            (
                RegistryKind.AUTHORIZATION,
                "UC01-P001-AUTH-IN",
            ),
            (
                RegistryKind.SOURCE,
                "UC01-AUTHORITY",
            ),
        }


@pytest.mark.parametrize(
    "authorization_id, expected",
    [
        (None, TruthValue.UNKNOWN),

        (
            "UNKNOWN-AUTHORIZATION-001",
            TruthValue.UNKNOWN,
        ),

        (
            "UC01-P001-AUTH-OUT",
            TruthValue.FALSE,
        ),
    ],
)
def test_basic_authorization_failures(
    environment,
    authorization_id,
    expected,
):

    with evaluation(environment) as context:

        altered = change_claim(
            context,
            "authorization_id",
            authorization_id,
        )

        assert evaluate(
            altered,
            "basic_authorization_valid",
        ).truth == expected


def test_expired_inbound_authorization(
    environment,
):

    with evaluation(
        environment,
        evaluated_at=NOW + timedelta(hours=1),
    ) as context:

        assert evaluate(
            context,
            "basic_authorization_valid",
        ).truth == TruthValue.FALSE


def test_inactive_authorization_issuer(
    environment,
):

    connection, _ = environment

    registries = RegistryStore(connection)

    issuer = registries.sources.get_latest(
        "UC01-AUTHORITY"
    )

    inactive = issuer.model_copy(
        update={
            "status": SourceStatus.INACTIVE,

            "record_version":
                issuer.record_version + 1,
        }
    )

    registries.sources.append(inactive)

    with evaluation(environment) as context:

        assert evaluate(
            context,
            "basic_authorization_valid",
        ).truth == TruthValue.FALSE


def test_basic_authorization_is_not_exact_scope_validation(
    environment,
):

    with evaluation(environment) as context:

        operation = context.request.operations[0]

        target = operation.target.model_copy(
            update={
                "resource_id": "DIFFERENT-OBSERVATION-001",
            }
        )

        value = operation.value.model_copy(
            update={
                "observation_id":
                    "DIFFERENT-OBSERVATION-001",
            }
        )

        payload = context.event.payload.model_copy(
            update={
                "observation_id":
                    "DIFFERENT-OBSERVATION-001",
            }
        )

        event = context.event.model_copy(
            update={"payload": payload}
        )

        altered = change_operation(
            context,
            target=target,
            value=value,
        )

        altered = replace(
            altered,
            event=event,
        )

        assert evaluate(
            altered,
            "transition_eligible",
        ).truth == TruthValue.TRUE

        # Basic scope remains valid.
        # Exact scope is an additional P1 responsibility.

        result = evaluate(
            altered,
            "basic_authorization_valid",
        )

        assert result.truth == TruthValue.TRUE

        assert {
            reference.registry

            for reference in context.registries.bindings()
        } == {
            RegistryKind.AUTHORIZATION,
            RegistryKind.SOURCE,
        }


@pytest.mark.parametrize(
    "field",
    [
        "authorization_id",
        "evidence_id",
        "verification_id",
    ],
)
def test_shared_observation_completeness(
    environment,
    field,
):

    with evaluation(environment) as context:

        altered = change_claim(
            context,
            field,
            None,
        )

        assert evaluate(
            altered,
            "shared_feedback_information_complete",
        ).truth == TruthValue.FALSE

        assert context.registries.bindings() == ()


@pytest.mark.parametrize(
    "defect",
    [
        "future_occurrence",
        "early_receipt",
        "early_request",
        "early_evaluation",
    ],
)
def test_invalid_feedback_timestamp_order(
    environment,
    defect,
):

    with evaluation(environment) as context:

        if defect == "future_occurrence":

            event = context.event.model_copy(
                update={
                    "occurred_at": NOW + timedelta(seconds=1),
                }
            )

            altered = replace(
                context,
                event=event,
            )

        elif defect == "early_receipt":

            event = context.event.model_copy(
                update={
                    "received_at":
                        context.event.occurred_at
                        - timedelta(seconds=1),
                }
            )

            altered = replace(
                context,
                event=event,
            )

        elif defect == "early_request":

            transition = context.request.model_copy(
                update={
                    "requested_at":
                        context.event.received_at
                        - timedelta(seconds=1),
                }
            )

            altered = replace(
                context,
                request=transition,
            )

        else:

            altered = replace(
                context,
                evaluated_at=NOW - timedelta(seconds=1),
            )

        assert evaluate(
            altered,
            "feedback_time_order_valid",
        ).truth == TruthValue.FALSE


def test_inbound_state_version_mismatch(
    environment,
):

    with evaluation(environment) as context:

        transition = context.request.model_copy(
            update={
                "expected_state_version": 99,
            }
        )

        altered = replace(
            context,
            request=transition,
        )

        assert evaluate(
            altered,
            "state_version_matches",
        ).truth == TruthValue.FALSE


@pytest.mark.parametrize(
    "status, expected",
    [
        (None, TruthValue.UNKNOWN),

        ("EXACT_REPLAY", TruthValue.FALSE),

        ("TRANSITION_CONFLICT", TruthValue.FALSE),

        ("EVENT_CONTENT_CONFLICT", TruthValue.FALSE),

        ("EVENT_ALREADY_COMMITTED", TruthValue.FALSE),
    ],
)
def test_nonnew_operation_statuses(
    environment,
    status,
    expected,
):

    with evaluation(environment) as context:

        idempotency = (
            None

            if status is None

            else SimpleNamespace(
                status=status,
            )
        )

        altered = replace(
            context,
            idempotency=idempotency,
        )

        assert evaluate(
            altered,
            "operation_is_new",
        ).truth == expected


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
def test_shared_inbound_rule_coverage(
    environment,
    variant,
):

    with evaluation(
        environment,
        variant=variant,
    ) as context:

        rules = [
            rule

            for rule in context.policy_set.rules

            if rule.direction == PolicyDirection.INBOUND

            and rule.condition_key
            in SHARED_INBOUND_CONDITION_KEYS
        ]

        assert len(rules) == 9

        assert {
            rule.condition_key
            for rule in rules
        } == SHARED_INBOUND_CONDITION_KEYS

        assert {
            rule.applicability_key
            for rule in rules
        } == SHARED_INBOUND_APPLICABILITY_KEYS


def test_unknown_shared_inbound_condition_rejected(
    environment,
):

    with evaluation(environment) as context:

        rule = get_rule(
            context,
            "transition_eligible",
        )

        altered = rule.model_copy(
            update={
                "condition_key": "unknown_condition",
            }
        )

        with pytest.raises(
            SharedInboundConditionError,
            match="Unregistered shared inbound condition",
        ):

            evaluate_shared_inbound_condition(
                context,
                altered,
            )
