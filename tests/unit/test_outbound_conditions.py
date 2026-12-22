from __future__ import annotations

import json

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sa_dtag.governance.conditions.outbound import (
    OUTBOUND_CONDITION_KEYS,
    OUTBOUND_APPLICABILITY_KEYS,
    OutboundConditionError,
    evaluate_outbound_condition,
    evaluate_outbound_applicability,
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
    SourceRecord,
    SourceStatus,
    EvidenceRecord,
    VerificationRecord,
    AuthorizationRecord,
)

from sa_dtag.schemas.common import TruthValue

from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    PolicyDirection,
    RegistryKind,
)

from sa_dtag.schemas.requests import RecommendationCandidate

from sa_dtag.schemas.state import (
    DigitalTwinState,
    ClinicalRestrictionReference,
)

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
        tmp_path / "outbound_conditions.sqlite3"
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

        candidates = read_records(
            "recommendations.json",
            RecommendationCandidate,
        )

        requests = RequestStore(connection)

        for candidate in candidates:

            requests.candidates.append(candidate)

        yield connection, candidates

    finally:

        connection.close()


@contextmanager
def evaluation(
    environment,
    domain="UC01",
    patient="P001",
    activity="REM",
    variant=ExperimentalVariant.B1,
    evaluated_at=NOW,
):

    connection, candidates = environment

    candidate = next(
        item for item in candidates

        if item.patient_id == f"{domain}-{patient}"

        and item.activity.activity_id
        == f"{domain}-{activity}-001"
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
            candidate,
            policies,
            configuration,
            evaluated_at,
        ) as context:

            yield context


def get_rule(context, condition_key):

    return next(
        rule for rule in context.policy_set.rules

        if rule.direction == PolicyDirection.OUTBOUND

        and rule.condition_key == condition_key
    )


def evaluate(context, condition_key):

    return evaluate_outbound_condition(
        context,
        get_rule(
            context,
            condition_key,
        ),
    )


def authorization_applicability(context):

    rule = get_rule(
        context,
        "outbound_authorization_valid",
    )

    return evaluate_outbound_applicability(
        context,
        rule,
    )


def change_activity(context, **updates):

    activity = context.request.activity.model_copy(
        update=updates
    )

    candidate = context.request.model_copy(
        update={"activity": activity}
    )

    return replace(
        context,
        request=candidate,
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
    "activity, expected",
    [
        ("EDU", TruthValue.FALSE),
        ("REM", TruthValue.TRUE),
    ],
)
def test_catalogue_and_restricted_applicability(
    environment,
    variant,
    domain,
    activity,
    expected,
):

    with evaluation(
        environment,
        domain=domain,
        variant=variant,
        activity=activity,
    ) as context:

        assert evaluate(
            context,
            "activity_eligible",
        ).truth == TruthValue.TRUE

        assert (
            authorization_applicability(context).truth
            == expected
        )


@pytest.mark.parametrize(
    "field, value, expected_applicability",
    [
        (
            "activity_id",
            "UNKNOWN-ACTIVITY-001",
            TruthValue.UNKNOWN,
        ),
        (
            "catalogue_version",
            "unknown-version",
            TruthValue.UNKNOWN,
        ),
        (
            "message",
            "Unconfigured activity content.",
            TruthValue.TRUE,
        ),
    ],
)
def test_ineligible_activity(
    environment,
    field,
    value,
    expected_applicability,
):

    with evaluation(environment) as context:

        altered = change_activity(
            context,
            **{field: value},
        )

        assert evaluate(
            altered,
            "activity_eligible",
        ).truth == TruthValue.FALSE

        assert (
            authorization_applicability(altered).truth
            == expected_applicability
        )


def test_preferred_activity_is_not_mandatory(
    environment,
):

    with evaluation(environment) as context:

        assert (
            context.request.activity.activity_id

            not in context.state.profile.preferred_activity_ids
        )

        assert evaluate(
            context,
            "participation_prohibited",
        ).truth == TruthValue.FALSE


@pytest.mark.parametrize(
    "withdrawal",
    ["DISABLED", "OPT_OUT"],
)
def test_participation_prohibition(
    environment,
    withdrawal,
):

    with evaluation(environment) as context:

        if withdrawal == "DISABLED":

            updates = {
                "participation_enabled": False,
            }

        else:

            updates = {
                "opted_out_activity_ids": (
                    context.request.activity.activity_id,
                ),
            }

        profile = context.state.profile.model_copy(
            update=updates
        )

        state = context.state.model_copy(
            update={"profile": profile}
        )

        altered = replace(
            context,
            state=state,
        )

        assert evaluate(
            altered,
            "participation_prohibited",
        ).truth == TruthValue.TRUE


def test_missing_state_preserves_uncertainty(
    environment,
):

    with evaluation(environment) as context:

        altered = replace(
            context,
            state=None,
        )

        for key in (
            "participation_prohibited",
            "explicit_restriction_applies",
            "recommendation_information_complete",
        ):

            assert evaluate(
                altered,
                key,
            ).truth == TruthValue.UNKNOWN


def test_revoked_permission_is_explicit_restriction(
    environment,
):

    with evaluation(
        environment,
        patient="P003",
    ) as context:

        assert evaluate(
            context,
            "explicit_restriction_applies",
        ).truth == TruthValue.TRUE


def test_unmapped_restriction_is_unknown(
    environment,
):

    with evaluation(environment) as context:

        restriction = (
            ClinicalRestrictionReference.model_validate(
                {
                    "restriction_id": "TEST-RESTRICTION-001",
                    "authorization_id":
                        context.request.claims.authorization_id,
                    "origin": "INITIAL_FIXTURE",
                    "decision_id": None,
                }
            )
        )

        clinical = context.state.clinical_relevant.model_copy(
            update={
                "restrictions": (restriction,),
            }
        )

        state = context.state.model_copy(
            update={
                "clinical_relevant": clinical,
            }
        )

        altered = replace(
            context,
            state=state,
        )

        assert evaluate(
            altered,
            "explicit_restriction_applies",
        ).truth == TruthValue.UNKNOWN


@pytest.mark.parametrize(
    "patient, expected",
    [
        ("P001", TruthValue.TRUE),
        ("P002", TruthValue.UNKNOWN),
        ("P003", TruthValue.FALSE),
        ("P004", TruthValue.FALSE),
    ],
)
def test_authorization_fixture_outcomes(
    environment,
    patient,
    expected,
):

    with evaluation(
        environment,
        patient=patient,
    ) as context:

        result = evaluate(
            context,
            "outbound_authorization_valid",
        )

        assert result.truth == expected

        if expected == TruthValue.TRUE:

            kinds = {
                reference.registry
                for reference in result.supporting_refs
            }

            assert kinds == {
                RegistryKind.AUTHORIZATION,
                RegistryKind.SOURCE,
            }


def test_unregistered_authorization_is_unknown(
    environment,
):

    with evaluation(environment) as context:

        claims = context.request.claims.model_copy(
            update={
                "authorization_id": "UNKNOWN-AUTH-001",
            }
        )

        candidate = context.request.model_copy(
            update={"claims": claims}
        )

        altered = replace(
            context,
            request=candidate,
        )

        result = evaluate(
            altered,
            "outbound_authorization_valid",
        )

        assert result.truth == TruthValue.UNKNOWN

        assert result.supporting_refs == ()


def test_authorization_wrong_patient_scope(
    environment,
):

    with evaluation(environment) as context:

        candidate = context.request.model_copy(
            update={
                "patient_id": "UC01-P002",
            }
        )

        altered = replace(
            context,
            request=candidate,
        )

        assert evaluate(
            altered,
            "outbound_authorization_valid",
        ).truth == TruthValue.FALSE


@pytest.mark.parametrize(
    "offset, expected",
    [
        (-1, TruthValue.TRUE),
        (1, TruthValue.FALSE),
    ],
)
def test_authorization_interval_boundaries(
    environment,
    offset,
    expected,
):

    with evaluation(
        environment,
        evaluated_at=NOW + timedelta(days=offset),
    ) as context:

        assert evaluate(
            context,
            "outbound_authorization_valid",
        ).truth == expected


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

        result = evaluate(
            context,
            "outbound_authorization_valid",
        )

        assert result.truth == TruthValue.FALSE

        assert len(result.supporting_refs) == 2


def test_registered_recommendation_source(
    environment,
):

    with evaluation(environment) as context:

        result = evaluate(
            context,
            "outbound_source_valid",
        )

        assert result.truth == TruthValue.TRUE

        assert len(result.supporting_refs) == 1

        assert (
            result.supporting_refs[0].record_id
            == context.source_id
        )


@pytest.mark.parametrize(
    "updates, expected",
    [
        (
            {"source_id": "UNKNOWN-SOURCE-001"},
            TruthValue.UNKNOWN,
        ),
        (
            {"source_id": "UC01-AUTHORITY"},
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

        candidate = context.request.model_copy(
            update=updates
        )

        altered = replace(
            context,
            request=candidate,
        )

        assert evaluate(
            altered,
            "outbound_source_valid",
        ).truth == expected


def test_inactive_recommendation_source(
    environment,
):

    connection, _ = environment

    registries = RegistryStore(connection)

    source = registries.sources.get_latest(
        "UC01-PERSONALIZER"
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
            "outbound_source_valid",
        ).truth == TruthValue.FALSE


def test_state_version_mismatch(
    environment,
):

    with evaluation(environment) as context:

        candidate = context.request.model_copy(
            update={
                "expected_state_version": 99,
            }
        )

        altered = replace(
            context,
            request=candidate,
        )

        assert evaluate(
            altered,
            "recommendation_information_complete",
        ).truth == TruthValue.FALSE


def test_state_snapshot_newer_than_candidate(
    environment,
):

    with evaluation(environment) as context:

        state = context.state.model_copy(
            update={
                "updated_at": NOW + timedelta(seconds=1),
            }
        )

        altered = replace(
            context,
            state=state,
        )

        assert evaluate(
            altered,
            "recommendation_information_complete",
        ).truth == TruthValue.FALSE


@pytest.mark.parametrize(
    "age, order_expected, freshness_expected",
    [
        (
            -1,
            TruthValue.FALSE,
            TruthValue.FALSE,
        ),
        (
            0,
            TruthValue.TRUE,
            TruthValue.TRUE,
        ),
        (
            899,
            TruthValue.TRUE,
            TruthValue.TRUE,
        ),
        (
            900,
            TruthValue.TRUE,
            TruthValue.FALSE,
        ),
    ],
)
def test_recommendation_time_boundaries(
    environment,
    age,
    order_expected,
    freshness_expected,
):

    with evaluation(
        environment,
        evaluated_at=NOW + timedelta(seconds=age),
    ) as context:

        assert evaluate(
            context,
            "recommendation_time_order_valid",
        ).truth == order_expected

        assert evaluate(
            context,
            "recommendation_fresh",
        ).truth == freshness_expected


def test_missing_freshness_parameter_fails_safely(
    environment,
):

    with evaluation(environment) as context:

        rule = get_rule(
            context,
            "recommendation_fresh",
        )

        altered = rule.model_copy(
            update={"parameters": ()}
        )

        with pytest.raises(OutboundConditionError):

            evaluate_outbound_condition(
                context,
                altered,
            )


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
def test_outbound_condition_coverage(
    environment,
    variant,
):

    with evaluation(
        environment,
        variant=variant,
    ) as context:

        rules = [
            rule for rule in context.policy_set.rules

            if rule.direction == PolicyDirection.OUTBOUND
        ]

        assert len(rules) == 9

        assert {
            rule.condition_key
            for rule in rules
        } == OUTBOUND_CONDITION_KEYS

        assert {
            rule.applicability_key
            for rule in rules
        } == OUTBOUND_APPLICABILITY_KEYS

        for rule in rules:

            applicability = evaluate_outbound_applicability(
                context,
                rule,
            )

            if applicability.truth == TruthValue.TRUE:

                result = evaluate_outbound_condition(
                    context,
                    rule,
                )

                assert result.truth != TruthValue.UNKNOWN


def test_unknown_outbound_condition_rejected(
    environment,
):

    with evaluation(environment) as context:

        rule = get_rule(
            context,
            "activity_eligible",
        )

        altered = rule.model_copy(
            update={
                "condition_key": "unregistered_condition",
            }
        )

        with pytest.raises(
            OutboundConditionError,
            match="Unregistered outbound condition",
        ):

            evaluate_outbound_condition(
                context,
                altered,
            )
