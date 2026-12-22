from __future__ import annotations

import json

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sa_dtag.governance import predicate_registry

from sa_dtag.governance.context import governance_evaluation_scope

from sa_dtag.governance.policy_loader import load_policy_set

from sa_dtag.governance.predicate_registry import (
    PredicateRegistry,
    PredicateRegistryError,
    evaluate_governance_context,
    validate_policy_coverage,
)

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
    EvidenceStatus,
    SourceRecord,
    SourceStatus,
    VerificationRecord,
    VerificationStatus,
)

from sa_dtag.schemas.common import (
    InboundDecision,
    OutboundDecision,
)

from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    PolicyDirection,
    RegistryKind,
)

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    RecommendationCandidate,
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
        tmp_path / "governance_evaluation.sqlite3"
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

        events = read_records(
            "feedback_events.json",
            FeedbackEvent,
        )

        transitions = read_records(
            "state_transitions.json",
            StateTransition,
        )

        requests = RequestStore(connection)

        for candidate in candidates:

            requests.candidates.append(candidate)

        for event in events:

            requests.feedback.append(event)

        for transition in transitions:

            requests.transitions.append(transition)

        yield connection, candidates, transitions

    finally:

        connection.close()


def get_candidate(
    environment,
    domain,
    patient="P001",
    activity="REM",
):

    _, candidates, _ = environment

    return next(
        item for item in candidates

        if item.patient_id == f"{domain}-{patient}"

        and item.activity.activity_id
        == f"{domain}-{activity}-001"
    )


def get_transition(
    environment,
    domain,
    suffix="OBS",
):

    _, _, transitions = environment

    return next(
        item for item in transitions

        if item.event_id == f"{domain}-P001-EVT-{suffix}"
    )


@contextmanager
def evaluation(
    environment,
    request,
    variant,
    evaluated_at=NOW,
):

    connection, _, _ = environment

    configuration = load_domain_configuration(
        ROOT / "configs" / "domains"
        / f"{request.domain_id.lower()}.yaml",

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
            request,
            policies,
            configuration,
            evaluated_at,
        ) as context:

            yield context


def evaluate(
    environment,
    request,
    variant,
    evaluated_at=NOW,
):

    with evaluation(
        environment,
        request,
        variant,
        evaluated_at,
    ) as context:

        return evaluate_governance_context(context)


def update_record(
    environment,
    repository_name,
    record_id,
    **updates,
):

    connection, _, _ = environment

    repository = getattr(
        RegistryStore(connection),
        repository_name,
    )

    current = repository.get_latest(
        record_id
    )

    revised = current.model_copy(
        update={
            **updates,

            "record_version":
                current.record_version + 1,
        }
    )

    repository.append(revised)

    return revised


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
@pytest.mark.parametrize(
    "domain",
    ["UC01", "UC02"],
)
@pytest.mark.parametrize(
    "patient, activity, expected",
    [
        (
            "P001",
            "EDU",
            OutboundDecision.APPROVE,
        ),

        (
            "P001",
            "REM",
            OutboundDecision.APPROVE,
        ),

        (
            "P002",
            "REM",
            OutboundDecision.DEFER,
        ),

        (
            "P003",
            "REM",
            OutboundDecision.REJECT,
        ),

        (
            "P004",
            "REM",
            OutboundDecision.REJECT,
        ),
    ],
)
def test_complete_outbound_evaluation(
    environment,

    variant,
    domain,
    patient,
    activity,
    expected,
):

    candidate = get_candidate(
        environment,
        domain,
        patient,
        activity,
    )

    resolution = evaluate(
        environment,
        candidate,
        variant,
    )

    assert resolution.outcome == expected

    assert len(
        resolution.policy_evaluations
    ) == 13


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
def test_complete_inbound_evaluation(
    environment,

    variant,
    domain,
    suffix,
):

    transition = get_transition(
        environment,
        domain,
        suffix,
    )

    resolution = evaluate(
        environment,
        transition,
        variant,
    )

    assert (
        resolution.outcome

        == InboundDecision.AUTHORIZE_UPDATE
    )

    expected_rule_count = (
        13

        if variant == ExperimentalVariant.B1

        else 19
    )

    assert len(
        resolution.policy_evaluations
    ) == expected_rule_count

    kinds = {
        reference.registry

        for reference in resolution.registry_bindings
    }

    expected_kinds = {
        RegistryKind.SOURCE
    }

    if suffix == "OBS":

        expected_kinds.add(
            RegistryKind.AUTHORIZATION
        )

        if variant == ExperimentalVariant.P1:

            expected_kinds.update(
                {
                    RegistryKind.EVIDENCE,

                    RegistryKind.VERIFICATION,
                }
            )

    assert kinds == expected_kinds


@pytest.mark.parametrize(
    "scenario, b1_expected, p1_expected",
    [
        (
            "conflicting_evidence",

            InboundDecision.AUTHORIZE_UPDATE,

            InboundDecision.REJECT,
        ),

        (
            "withdrawn_evidence",

            InboundDecision.AUTHORIZE_UPDATE,

            InboundDecision.REJECT,
        ),

        (
            "invalid_verification",

            InboundDecision.AUTHORIZE_UPDATE,

            InboundDecision.REJECT,
        ),

        (
            "unverified_evidence",

            InboundDecision.AUTHORIZE_UPDATE,

            InboundDecision.QUARANTINE,
        ),

        (
            "verification_digest_mismatch",

            InboundDecision.AUTHORIZE_UPDATE,

            InboundDecision.QUARANTINE,
        ),

        (
            "wrong_exact_scope",

            InboundDecision.AUTHORIZE_UPDATE,

            InboundDecision.REJECT,
        ),

        (
            "missing_exact_scope",

            InboundDecision.AUTHORIZE_UPDATE,

            InboundDecision.QUARANTINE,
        ),

        (
            "stale_evidence",

            InboundDecision.AUTHORIZE_UPDATE,

            InboundDecision.QUARANTINE,
        ),

        (
            "inactive_source",

            InboundDecision.REJECT,

            InboundDecision.REJECT,
        ),

        (
            "expired_authorization",

            InboundDecision.REJECT,

            InboundDecision.REJECT,
        ),
    ],
)
def test_comparative_governance_resolution(
    environment,

    scenario,
    b1_expected,
    p1_expected,
):

    evaluated_at = NOW

    if scenario == "conflicting_evidence":

        update_record(
            environment,
            "evidence",
            "UC01-P001-EVD-001",
            status=EvidenceStatus.CONFLICTED,
        )

    elif scenario == "withdrawn_evidence":

        update_record(
            environment,
            "evidence",
            "UC01-P001-EVD-001",
            status=EvidenceStatus.WITHDRAWN,
        )

    elif scenario == "invalid_verification":

        update_record(
            environment,
            "verification",
            "UC01-P001-VER-001",
            status=VerificationStatus.INVALID,
        )

    elif scenario == "unverified_evidence":

        update_record(
            environment,
            "verification",
            "UC01-P001-VER-001",
            status=VerificationStatus.UNVERIFIED,
        )

    elif scenario == "verification_digest_mismatch":

        update_record(
            environment,
            "verification",
            "UC01-P001-VER-001",
            evidence_record_sha256="0" * 64,
        )

    elif scenario in {
        "wrong_exact_scope",
        "missing_exact_scope",
    }:

        connection, _, _ = environment

        authorization = RegistryStore(
            connection
        ).authorizations.get_latest(
            "UC01-P001-AUTH-IN"
        )

        scope = authorization.scope.model_copy(
            update={
                "value_sha256": (
                    "0" * 64

                    if scenario == "wrong_exact_scope"

                    else None
                ),
            }
        )

        update_record(
            environment,
            "authorizations",
            "UC01-P001-AUTH-IN",
            scope=scope,
        )

    elif scenario == "stale_evidence":

        evaluated_at = NOW + timedelta(minutes=50)

    elif scenario == "inactive_source":

        update_record(
            environment,
            "sources",
            "UC01-P001-DEVICE",
            status=SourceStatus.INACTIVE,
        )

    elif scenario == "expired_authorization":

        evaluated_at = NOW + timedelta(hours=1)

    transition = get_transition(
        environment,
        "UC01",
    )

    b1 = evaluate(
        environment,
        transition,
        ExperimentalVariant.B1,
        evaluated_at,
    )

    p1 = evaluate(
        environment,
        transition,
        ExperimentalVariant.P1,
        evaluated_at,
    )

    assert b1.outcome == b1_expected

    assert p1.outcome == p1_expected


@pytest.mark.parametrize(
    "domain",
    ["UC01", "UC02"],
)
def test_outbound_trace_equivalence(
    environment,
    domain,
):

    candidate = get_candidate(
        environment,
        domain,
    )

    b1 = evaluate(
        environment,
        candidate,
        ExperimentalVariant.B1,
    )

    p1 = evaluate(
        environment,
        candidate,
        ExperimentalVariant.P1,
    )

    assert b1.outcome == p1.outcome

    assert (
        b1.policy_evaluations
        == p1.policy_evaluations
    )

    assert (
        b1.registry_bindings
        == p1.registry_bindings
    )


def test_evaluation_does_not_execute(
    environment,
):

    connection, _, _ = environment

    transition = get_transition(
        environment,
        "UC01",
    )

    states = DigitalTwinStateStore(
        connection
    )

    before = states.get_current(
        transition.patient_id,
        transition.domain_id,
    )

    result = evaluate(
        environment,
        transition,
        ExperimentalVariant.P1,
    )

    assert (
        result.outcome
        == InboundDecision.AUTHORIZE_UPDATE
    )

    after = states.get_current(
        transition.patient_id,
        transition.domain_id,
    )

    assert before == after

    for table in (
        "governance_decisions",
        "execution_records",
        "committed_transitions",
    ):

        count = connection.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]

        assert count == 0


@pytest.mark.parametrize(
    "defect",
    [
        "missing_rule",

        "unknown_condition",

        "wrong_applicability",

        "enhanced_rule_in_b1",
    ],
)
def test_invalid_predicate_coverage_rejected(
    defect,
):

    b1 = load_policy_set(
        ROOT,
        ExperimentalVariant.B1,
    )

    rules = list(b1.rules)

    if defect == "missing_rule":

        rules.pop()

    elif defect == "unknown_condition":

        rules[0] = rules[0].model_copy(
            update={
                "condition_key":
                    "unregistered_condition",
            }
        )

    elif defect == "wrong_applicability":

        rules[0] = rules[0].model_copy(
            update={
                "applicability_key":
                    "restricted_feedback",
            }
        )

    else:

        p1 = load_policy_set(
            ROOT,
            ExperimentalVariant.P1,
        )

        enhanced = next(
            rule for rule in p1.rules

            if rule.condition_key
            == "evidence_provenance_valid"
        )

        rules.append(enhanced)

    altered = b1.model_copy(
        update={
            "rules": tuple(rules),
        }
    )

    with pytest.raises(PredicateRegistryError):

        validate_policy_coverage(altered)


def test_external_rule_rejected(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    with evaluation(
        environment,
        candidate,
        ExperimentalVariant.B1,
    ) as context:

        registry = PredicateRegistry(
            context
        )

        rule = next(
            item for item in context.policy_set.rules

            if item.direction == PolicyDirection.OUTBOUND
        )

        altered = rule.model_copy(
            update={
                "reason_code": "EXTERNAL-RULE",
            }
        )

        with pytest.raises(
            PredicateRegistryError,
            match="not part of the current policy set",
        ):

            registry.resolve_condition(altered)


def test_cross_direction_dispatch_rejected(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    with evaluation(
        environment,
        candidate,
        ExperimentalVariant.B1,
    ) as context:

        registry = PredicateRegistry(
            context
        )

        rule = next(
            item for item in context.policy_set.rules

            if item.direction == PolicyDirection.INBOUND
        )

        with pytest.raises(
            PredicateRegistryError,
            match="direction does not match",
        ):

            registry.resolve_condition(rule)


def test_prepopulated_registry_scope_rejected(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    with evaluation(
        environment,
        candidate,
        ExperimentalVariant.B1,
    ) as context:

        context.registries.source(
            candidate.source_id
        )

        with pytest.raises(
            PredicateRegistryError,
            match="fresh registry scope",
        ):

            evaluate_governance_context(context)


def test_unaccounted_registry_binding_rejected(
    environment,
    monkeypatch,
):

    original = (
        predicate_registry.evaluate_outbound_condition
    )

    def incomplete_trace(context, rule):

        result = original(
            context,
            rule,
        )

        if rule.condition_key == "outbound_source_valid":

            return result.model_copy(
                update={
                    "supporting_refs": (),
                }
            )

        return result

    monkeypatch.setattr(
        predicate_registry,

        "evaluate_outbound_condition",

        incomplete_trace,
    )

    candidate = get_candidate(
        environment,
        "UC01",
        activity="EDU",
    )

    with evaluation(
        environment,
        candidate,
        ExperimentalVariant.B1,
    ) as context:

        with pytest.raises(
            PredicateRegistryError,
            match="does not account",
        ):

            evaluate_governance_context(context)


# Decision validity and expiration verification.

from dataclasses import replace

from sa_dtag.governance.decision_validity import (
    DecisionValidityError,
    calculate_decision_valid_until,
)

from sa_dtag.schemas.common import Direction


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
@pytest.mark.parametrize(
    "domain",
    ["UC01", "UC02"],
)
@pytest.mark.parametrize(
    "activity",
    ["EDU", "REM"],
)
def test_decision_validity_outbound_freshness(
    environment,
    variant,
    domain,
    activity,
):

    candidate = get_candidate(
        environment,
        domain,
        activity=activity,
    )

    with evaluation(
        environment,
        candidate,
        variant,
        NOW + timedelta(seconds=300),
    ) as context:

        resolution = evaluate_governance_context(
            context
        )

        assert resolution.outcome == OutboundDecision.APPROVE

        expiry = calculate_decision_valid_until(
            context,
            resolution,
        )

        assert expiry == NOW + timedelta(seconds=900)


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
def test_decision_validity_outbound_authorization(
    environment,
    variant,
):

    expected = NOW + timedelta(seconds=60)

    update_record(
        environment,
        "authorizations",
        "UC01-P001-AUTH-OUT",
        expires_at=expected,
    )

    candidate = get_candidate(
        environment,
        "UC01",
    )

    with evaluation(
        environment,
        candidate,
        variant,
    ) as context:

        resolution = evaluate_governance_context(
            context
        )

        assert resolution.outcome == OutboundDecision.APPROVE

        assert calculate_decision_valid_until(
            context,
            resolution,
        ) == expected


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
@pytest.mark.parametrize(
    "domain",
    ["UC01", "UC02"],
)
def test_decision_validity_engagement_completion(
    environment,
    variant,
    domain,
):

    transition = get_transition(
        environment,
        domain,
        "COMPLETION",
    )

    evaluated_at = NOW + timedelta(minutes=5)

    with evaluation(
        environment,
        transition,
        variant,
        evaluated_at,
    ) as context:

        resolution = evaluate_governance_context(
            context
        )

        assert (
            resolution.outcome
            == InboundDecision.AUTHORIZE_UPDATE
        )

        assert calculate_decision_valid_until(
            context,
            resolution,
        ) == evaluated_at + timedelta(seconds=900)


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
def test_decision_validity_restricted_inbound(
    environment,
    variant,
):

    transition = get_transition(
        environment,
        "UC01",
    )

    with evaluation(
        environment,
        transition,
        variant,
    ) as context:

        resolution = evaluate_governance_context(
            context
        )

        assert (
            resolution.outcome
            == InboundDecision.AUTHORIZE_UPDATE
        )

        assert calculate_decision_valid_until(
            context,
            resolution,
        ) == NOW + timedelta(seconds=900)


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
def test_decision_validity_inbound_authorization(
    environment,
    variant,
):

    expected = NOW + timedelta(seconds=60)

    update_record(
        environment,
        "authorizations",
        "UC01-P001-AUTH-IN",
        expires_at=expected,
    )

    transition = get_transition(
        environment,
        "UC01",
    )

    with evaluation(
        environment,
        transition,
        variant,
    ) as context:

        resolution = evaluate_governance_context(
            context
        )

        assert (
            resolution.outcome
            == InboundDecision.AUTHORIZE_UPDATE
        )

        assert calculate_decision_valid_until(
            context,
            resolution,
        ) == expected


@pytest.mark.parametrize(
    "variant, expected_minutes",
    [
        (ExperimentalVariant.B1, 60),

        (ExperimentalVariant.P1, 50),
    ],
)
def test_decision_validity_enhanced_freshness(
    environment,
    variant,
    expected_minutes,
):

    transition = get_transition(
        environment,
        "UC01",
    )

    evaluated_at = NOW + timedelta(minutes=45)

    with evaluation(
        environment,
        transition,
        variant,
        evaluated_at,
    ) as context:

        resolution = evaluate_governance_context(
            context
        )

        assert (
            resolution.outcome
            == InboundDecision.AUTHORIZE_UPDATE
        )

        assert calculate_decision_valid_until(
            context,
            resolution,
        ) == NOW + timedelta(
            minutes=expected_minutes
        )


@pytest.mark.parametrize(
    "scenario",
    [
        "defer",

        "outbound_reject",

        "quarantine",

        "inbound_reject",
    ],
)
def test_decision_validity_non_authorizing(
    environment,
    scenario,
):

    variant = ExperimentalVariant.B1

    evaluated_at = NOW

    if scenario == "defer":

        request = get_candidate(
            environment,
            "UC01",
            patient="P002",
        )

        expected = OutboundDecision.DEFER

    elif scenario == "outbound_reject":

        request = get_candidate(
            environment,
            "UC01",
            patient="P003",
        )

        expected = OutboundDecision.REJECT

    elif scenario == "quarantine":

        update_record(
            environment,
            "verification",
            "UC01-P001-VER-001",
            status=VerificationStatus.UNVERIFIED,
        )

        request = get_transition(
            environment,
            "UC01",
        )

        variant = ExperimentalVariant.P1

        expected = InboundDecision.QUARANTINE

    else:

        request = get_transition(
            environment,
            "UC01",
        )

        evaluated_at = NOW + timedelta(hours=1)

        expected = InboundDecision.REJECT

    with evaluation(
        environment,
        request,
        variant,
        evaluated_at,
    ) as context:

        resolution = evaluate_governance_context(
            context
        )

        assert resolution.outcome == expected

        assert calculate_decision_valid_until(
            context,
            resolution,
        ) is None


def test_decision_validity_ignores_irrelevant_claim(
    environment,
):

    connection, _, _ = environment

    update_record(
        environment,
        "authorizations",
        "UC01-P001-AUTH-OUT",
        expires_at=NOW + timedelta(seconds=30),
    )

    candidate = get_candidate(
        environment,
        "UC01",
        activity="EDU",
    )

    claims = candidate.claims.model_copy(
        update={
            "authorization_id": "UC01-P001-AUTH-OUT",
        }
    )

    changed = candidate.model_copy(
        update={
            "candidate_id":
                "TEST-PUBLIC-WITH-AUTH-CLAIM",

            "claims": claims,
        }
    )

    RequestStore(
        connection
    ).candidates.append(changed)

    with evaluation(
        environment,
        changed,
        ExperimentalVariant.B1,
    ) as context:

        resolution = evaluate_governance_context(
            context
        )

        assert resolution.outcome == OutboundDecision.APPROVE

        assert calculate_decision_valid_until(
            context,
            resolution,
        ) == NOW + timedelta(seconds=900)


def test_decision_validity_missing_registry_binding(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    with evaluation(
        environment,
        candidate,
        ExperimentalVariant.B1,
    ) as context:

        resolution = evaluate_governance_context(
            context
        )

        altered = replace(
            resolution,

            registry_bindings=tuple(
                binding

                for binding in resolution.registry_bindings

                if binding.registry
                != RegistryKind.AUTHORIZATION
            ),
        )

        with pytest.raises(
            DecisionValidityError,
            match="registry bindings",
        ):

            calculate_decision_valid_until(
                context,
                altered,
            )


def test_decision_validity_direction_mismatch(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    with evaluation(
        environment,
        candidate,
        ExperimentalVariant.B1,
    ) as context:

        resolution = evaluate_governance_context(
            context
        )

        altered = replace(
            resolution,
            direction=Direction.INBOUND,
        )

        with pytest.raises(
            DecisionValidityError,
            match="directions do not match",
        ):

            calculate_decision_valid_until(
                context,
                altered,
            )


def test_decision_validity_no_positive_interval(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
        activity="EDU",
    )

    with evaluation(
        environment,
        candidate,
        ExperimentalVariant.B1,
    ) as context:

        resolution = evaluate_governance_context(
            context
        )

        altered_context = replace(
            context,

            evaluated_at=NOW + timedelta(
                seconds=900
            ),
        )

        with pytest.raises(
            DecisionValidityError,
            match="No positive decision validity interval",
        ):

            calculate_decision_valid_until(
                altered_context,
                resolution,
            )


def test_decision_validity_missing_policy_trace(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    with evaluation(
        environment,
        candidate,
        ExperimentalVariant.B1,
    ) as context:

        resolution = evaluate_governance_context(
            context
        )

        freshness_rule = next(
            rule

            for rule in context.policy_set.rules

            if rule.condition_key == "recommendation_fresh"
        )

        altered = replace(
            resolution,

            policy_evaluations=tuple(
                record

                for record in resolution.policy_evaluations

                if record.rule_id != freshness_rule.rule_id
            ),
        )

        with pytest.raises(
            DecisionValidityError,
            match="Required validity evaluation missing",
        ):

            calculate_decision_valid_until(
                context,
                altered,
            )


# Deterministic governance decision construction.

from sa_dtag.governance import decision_factory

from sa_dtag.governance.decision_factory import (
    DecisionConstructionError,
    construct_governance_decision,
    deterministic_decision_id,
    validate_decision_identity,
)

from sa_dtag.schemas.governance import (
    InboundDecisionRecord,
    OutboundDecisionRecord,
)

from sa_dtag.schemas.requests import (
    contract_digest,
    feedback_content_digest,
)


def construct_decision(
    environment,
    request,
    variant,
    evaluated_at=NOW,
):

    with evaluation(
        environment,
        request,
        variant,
        evaluated_at,
    ) as context:

        return construct_governance_decision(
            context
        )


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
@pytest.mark.parametrize(
    "domain",
    ["UC01", "UC02"],
)
def test_decision_construction_outbound(
    environment,
    variant,
    domain,
):

    candidate = get_candidate(
        environment,
        domain,
    )

    with evaluation(
        environment,
        candidate,
        variant,
    ) as context:

        decision = construct_governance_decision(
            context
        )

        assert isinstance(
            decision,
            OutboundDecisionRecord,
        )

        assert decision.outcome == OutboundDecision.APPROVE

        assert decision.evaluated_at == NOW

        assert (
            decision.valid_until

            == NOW + timedelta(seconds=900)
        )

        assert decision.binding.variant == variant

        assert decision.binding.request_id == candidate.candidate_id

        assert (
            decision.binding.request_sha256

            == contract_digest(candidate)
        )

        assert (
            decision.binding.policy_set_sha256

            == contract_digest(context.policy_set)
        )

        assert (
            decision.binding.registry_bindings

            == context.registries.bindings()
        )

        assert len(
            decision.policy_evaluations
        ) == 13

        assert decision.reason_codes

        assert decision.decision_id.startswith("DEC-")

        assert len(decision.decision_id) == 68

        validate_decision_identity(decision)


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
def test_decision_construction_inbound(
    environment,

    variant,
    domain,
    suffix,
):

    transition = get_transition(
        environment,
        domain,
        suffix,
    )

    with evaluation(
        environment,
        transition,
        variant,
    ) as context:

        decision = construct_governance_decision(
            context
        )

        assert isinstance(
            decision,
            InboundDecisionRecord,
        )

        assert (
            decision.outcome

            == InboundDecision.AUTHORIZE_UPDATE
        )

        assert (
            decision.binding.event_content_sha256

            == feedback_content_digest(
                context.event
            )
        )

        assert (
            decision.binding.request_sha256

            == contract_digest(transition)
        )

        assert (
            decision.binding.expected_state_version

            == transition.expected_state_version
        )

        expected_fields = context.request_binding_fields()

        for field, expected in expected_fields.items():

            assert getattr(
                decision.binding,
                field,
            ) == expected

        assert (
            decision.binding.registry_bindings

            == context.registries.bindings()
        )

        expected_count = (
            13

            if variant == ExperimentalVariant.B1

            else 19
        )

        assert len(
            decision.policy_evaluations
        ) == expected_count

        assert (
            decision.valid_until

            == NOW + timedelta(seconds=900)
        )

        validate_decision_identity(decision)


@pytest.mark.parametrize(
    "scenario",
    ["defer", "reject", "quarantine"],
)
def test_decision_construction_non_authorizing(
    environment,
    scenario,
):

    variant = ExperimentalVariant.B1

    if scenario == "defer":

        request = get_candidate(
            environment,
            "UC01",
            patient="P002",
        )

        expected = OutboundDecision.DEFER

    elif scenario == "reject":

        request = get_candidate(
            environment,
            "UC01",
            patient="P003",
        )

        expected = OutboundDecision.REJECT

    else:

        update_record(
            environment,
            "verification",
            "UC01-P001-VER-001",
            status=VerificationStatus.UNVERIFIED,
        )

        request = get_transition(
            environment,
            "UC01",
        )

        variant = ExperimentalVariant.P1

        expected = InboundDecision.QUARANTINE

    decision = construct_decision(
        environment,
        request,
        variant,
    )

    assert decision.outcome == expected

    assert decision.valid_until is None

    assert decision.reason_codes

    assert decision.policy_evaluations

    validate_decision_identity(decision)


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
def test_decision_construction_deterministic_replay(
    environment,
    variant,
):

    transition = get_transition(
        environment,
        "UC01",
    )

    first = construct_decision(
        environment,
        transition,
        variant,
    )

    second = construct_decision(
        environment,
        transition,
        variant,
    )

    assert first == second

    assert first.decision_id == second.decision_id

    assert (
        contract_digest(first)

        == contract_digest(second)
    )


def test_decision_construction_variant_identity(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    b1 = construct_decision(
        environment,
        candidate,
        ExperimentalVariant.B1,
    )

    p1 = construct_decision(
        environment,
        candidate,
        ExperimentalVariant.P1,
    )

    assert b1.outcome == p1.outcome

    assert (
        b1.policy_evaluations

        == p1.policy_evaluations
    )

    assert b1.decision_id != p1.decision_id

    assert (
        b1.binding.policy_set_sha256

        != p1.binding.policy_set_sha256
    )


def test_decision_construction_time_identity(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    first = construct_decision(
        environment,
        candidate,
        ExperimentalVariant.B1,
        NOW,
    )

    second = construct_decision(
        environment,
        candidate,
        ExperimentalVariant.B1,
        NOW + timedelta(seconds=1),
    )

    assert first.outcome == second.outcome

    assert first.decision_id != second.decision_id

    assert (
        first.binding

        == second.binding
    )


def test_decision_construction_registry_revision_identity(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    first = construct_decision(
        environment,
        candidate,
        ExperimentalVariant.B1,
    )

    update_record(
        environment,
        "sources",
        "UC01-PERSONALIZER",

        status=SourceStatus.ACTIVE,
    )

    second = construct_decision(
        environment,
        candidate,
        ExperimentalVariant.B1,
    )

    assert first.outcome == second.outcome

    assert first.decision_id != second.decision_id

    assert (
        first.binding.registry_bindings

        != second.binding.registry_bindings
    )


def test_decision_construction_content_integrity(
    environment,
):

    decision = construct_decision(
        environment,

        get_candidate(
            environment,
            "UC01",
        ),

        ExperimentalVariant.B1,
    )

    changed = decision.model_copy(
        update={
            "reason_codes":
                ("ALTERED-REASON",),
        }
    )

    assert (
        deterministic_decision_id(changed)

        != decision.decision_id
    )

    with pytest.raises(
        DecisionConstructionError,
        match="identity does not match",
    ):

        validate_decision_identity(changed)


def test_decision_construction_does_not_execute_or_persist(
    environment,
):

    connection, _, _ = environment

    transition = get_transition(
        environment,
        "UC01",
    )

    states = DigitalTwinStateStore(
        connection
    )

    before = states.get_current(
        transition.patient_id,
        transition.domain_id,
    )

    decision = construct_decision(
        environment,
        transition,
        ExperimentalVariant.P1,
    )

    assert (
        decision.outcome
        == InboundDecision.AUTHORIZE_UPDATE
    )

    after = states.get_current(
        transition.patient_id,
        transition.domain_id,
    )

    assert before == after

    for table in (
        "governance_decisions",

        "execution_records",

        "committed_transitions",
    ):

        count = connection.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]

        assert count == 0


def test_decision_construction_evaluation_failure_propagates(
    environment,
    monkeypatch,
):

    def fail_evaluation(context):

        raise RuntimeError(
            "Simulated governance evaluation failure"
        )

    monkeypatch.setattr(
        decision_factory,

        "evaluate_governance_context",

        fail_evaluation,
    )

    candidate = get_candidate(
        environment,
        "UC01",
    )

    with evaluation(
        environment,
        candidate,
        ExperimentalVariant.B1,
    ) as context:

        with pytest.raises(
            RuntimeError,
            match="Simulated governance evaluation failure",
        ):

            construct_governance_decision(
                context
            )


def test_decision_construction_requires_fresh_scope(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    with evaluation(
        environment,
        candidate,
        ExperimentalVariant.B1,
    ) as context:

        context.registries.source(
            candidate.source_id
        )

        with pytest.raises(
            PredicateRegistryError,
            match="fresh registry scope",
        ):

            construct_governance_decision(
                context
            )


def test_decision_construction_identity_is_not_circular(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    decision = construct_decision(
        environment,
        candidate,
        ExperimentalVariant.B1,
    )

    changed = decision.model_copy(
        update={
            "decision_id": "DIFFERENT-IDENTIFIER",
        }
    )

    assert (
        deterministic_decision_id(changed)

        == decision.decision_id
    )

    with pytest.raises(
        DecisionConstructionError,
    ):

        validate_decision_identity(changed)


# Transactional governance decision registration.

from sa_dtag.governance.context import GovernanceContextError

from sa_dtag.governance.decision_service import (
    DecisionRegistrationError,
    DecisionRegistrationStatus,
    GovernanceDecisionService,
)

from sa_dtag.persistence.commit_coordinator import (
    CommitCoordinator,
)

from sa_dtag.persistence.decision_store import (
    GovernanceDecisionStore,
)


def provide_policy(variant, domain_id):

    return load_policy_set(
        ROOT,
        variant,
    )


def provide_configuration(domain_id):

    return load_domain_configuration(
        ROOT / "configs" / "domains"
        / f"{domain_id.lower()}.yaml",

        ROOT / "configs" / "domains"
        / "shared_feedback_v1.yaml",
    )


def make_decision_service(
    environment,
    policy_provider=provide_policy,
    configuration_provider=provide_configuration,
):

    connection, _, _ = environment

    return GovernanceDecisionService(
        connection,

        policy_provider=policy_provider,

        configuration_provider=configuration_provider,
    )


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
@pytest.mark.parametrize(
    "direction",
    list(Direction),
)
def test_decision_registration_authorizing(
    environment,
    variant,
    direction,
):

    connection, _, _ = environment

    if direction == Direction.OUTBOUND:

        request = get_candidate(
            environment,
            "UC01",
        )

        expected = OutboundDecision.APPROVE

    else:

        request = get_transition(
            environment,
            "UC01",
        )

        expected = InboundDecision.AUTHORIZE_UPDATE

    states = DigitalTwinStateStore(
        connection
    )

    before = states.get_current(
        request.patient_id,
        request.domain_id,
    )

    service = make_decision_service(
        environment
    )

    result = service.generate_and_register(
        request,
        variant,
        NOW,
    )

    assert result.status == DecisionRegistrationStatus.REGISTERED

    assert result.inserted is True

    assert result.decision.outcome == expected

    assert result.committed_replay is None

    store = GovernanceDecisionStore(
        connection
    )

    assert store.count() == 1

    assert store.get(
        result.decision.decision_id
    ) == result.decision

    assert not connection.in_transaction

    assert states.get_current(
        request.patient_id,
        request.domain_id,
    ) == before

    for table in (
        "execution_records",
        "committed_transitions",
    ):

        count = connection.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]

        assert count == 0


@pytest.mark.parametrize(
    "scenario",
    ["defer", "reject", "quarantine"],
)
def test_decision_registration_non_authorizing(
    environment,
    scenario,
):

    variant = ExperimentalVariant.B1

    if scenario == "defer":

        request = get_candidate(
            environment,
            "UC01",
            patient="P002",
        )

        expected = OutboundDecision.DEFER

    elif scenario == "reject":

        request = get_candidate(
            environment,
            "UC01",
            patient="P003",
        )

        expected = OutboundDecision.REJECT

    else:

        update_record(
            environment,
            "verification",
            "UC01-P001-VER-001",
            status=VerificationStatus.UNVERIFIED,
        )

        request = get_transition(
            environment,
            "UC01",
        )

        variant = ExperimentalVariant.P1

        expected = InboundDecision.QUARANTINE

    result = make_decision_service(
        environment
    ).generate_and_register(
        request,
        variant,
        NOW,
    )

    assert result.inserted

    assert result.decision.outcome == expected

    assert result.decision.valid_until is None

    connection, _, _ = environment

    assert GovernanceDecisionStore(
        connection
    ).count() == 1


@pytest.mark.parametrize(
    "variant",
    list(ExperimentalVariant),
)
def test_decision_registration_identical_replay(
    environment,
    variant,
):

    transition = get_transition(
        environment,
        "UC01",
    )

    service = make_decision_service(
        environment
    )

    first = service.generate_and_register(
        transition,
        variant,
        NOW,
    )

    second = service.generate_and_register(
        transition,
        variant,
        NOW,
    )

    assert first.status == DecisionRegistrationStatus.REGISTERED

    assert (
        second.status

        == DecisionRegistrationStatus.ALREADY_REGISTERED
    )

    assert first.decision == second.decision

    assert second.inserted is False

    connection, _, _ = environment

    assert GovernanceDecisionStore(
        connection
    ).count() == 1


def test_decision_registration_new_evaluation_time(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    service = make_decision_service(
        environment
    )

    first = service.generate_and_register(
        candidate,
        ExperimentalVariant.B1,
        NOW,
    )

    second = service.generate_and_register(
        candidate,
        ExperimentalVariant.B1,
        NOW + timedelta(seconds=1),
    )

    assert first.inserted

    assert second.inserted

    assert (
        first.decision.decision_id

        != second.decision.decision_id
    )

    connection, _, _ = environment

    assert GovernanceDecisionStore(
        connection
    ).count() == 2


def test_decision_registration_registry_revision(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    service = make_decision_service(
        environment
    )

    first = service.generate_and_register(
        candidate,
        ExperimentalVariant.B1,
        NOW,
    )

    update_record(
        environment,
        "sources",
        "UC01-PERSONALIZER",
        status=SourceStatus.ACTIVE,
    )

    second = service.generate_and_register(
        candidate,
        ExperimentalVariant.B1,
        NOW,
    )

    assert first.decision.outcome == second.decision.outcome

    assert (
        first.decision.decision_id

        != second.decision.decision_id
    )

    connection, _, _ = environment

    store = GovernanceDecisionStore(
        connection
    )

    assert store.count() == 2

    assert store.get(
        first.decision.decision_id
    ) == first.decision


def test_decision_registration_unpersisted_request(
    environment,
):

    candidate = get_candidate(
        environment,
        "UC01",
    ).model_copy(
        update={
            "candidate_id":
                "UNPERSISTED-REQUEST-001",
        }
    )

    with pytest.raises(
        GovernanceContextError,
        match="has not been persisted",
    ):

        make_decision_service(
            environment
        ).generate_and_register(
            candidate,
            ExperimentalVariant.B1,
            NOW,
        )

    connection, _, _ = environment

    assert GovernanceDecisionStore(
        connection
    ).count() == 0


def test_decision_registration_request_mismatch(
    environment,
):

    transition = get_transition(
        environment,
        "UC01",
    ).model_copy(
        update={
            "expected_state_version": 99,
        }
    )

    with pytest.raises(
        GovernanceContextError,
        match="differs from the persisted request",
    ):

        make_decision_service(
            environment
        ).generate_and_register(
            transition,
            ExperimentalVariant.B1,
            NOW,
        )


def test_decision_registration_wrong_policy_variant(
    environment,
):

    def wrong_variant(variant, domain_id):

        return load_policy_set(
            ROOT,
            ExperimentalVariant.P1,
        )

    service = make_decision_service(
        environment,

        policy_provider=wrong_variant,
    )

    with pytest.raises(
        DecisionRegistrationError,
        match="mismatched variant",
    ):

        service.generate_and_register(
            get_candidate(
                environment,
                "UC01",
            ),

            ExperimentalVariant.B1,

            NOW,
        )


def test_decision_registration_unavailable_policy(
    environment,
):

    def unavailable(*args):

        raise RuntimeError(
            "Simulated policy provider failure"
        )

    service = make_decision_service(
        environment,

        policy_provider=unavailable,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated policy provider failure",
    ):

        service.generate_and_register(
            get_candidate(
                environment,
                "UC01",
            ),

            ExperimentalVariant.B1,

            NOW,
        )

    connection, _, _ = environment

    assert GovernanceDecisionStore(
        connection
    ).count() == 0

    assert not connection.in_transaction


def test_decision_registration_wrong_domain_configuration(
    environment,
):

    service = make_decision_service(
        environment,

        configuration_provider=lambda domain_id:
            provide_configuration("UC02"),
    )

    with pytest.raises(
        GovernanceContextError,
        match="Domain configuration does not match",
    ):

        service.generate_and_register(
            get_candidate(
                environment,
                "UC01",
            ),

            ExperimentalVariant.B1,

            NOW,
        )


def test_decision_registration_atomic_rollback(
    environment,
    monkeypatch,
):

    original = (
        GovernanceDecisionStore.register_in_transaction
    )

    def fail_after_insert(self, decision):

        original(
            self,
            decision,
        )

        raise RuntimeError(
            "Simulated post-insert failure"
        )

    monkeypatch.setattr(
        GovernanceDecisionStore,

        "register_in_transaction",

        fail_after_insert,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated post-insert failure",
    ):

        make_decision_service(
            environment
        ).generate_and_register(
            get_candidate(
                environment,
                "UC01",
            ),

            ExperimentalVariant.B1,

            NOW,
        )

    connection, _, _ = environment

    assert GovernanceDecisionStore(
        connection
    ).count() == 0

    assert not connection.in_transaction


def test_decision_registration_readback_failure_rollback(
    environment,
    monkeypatch,
):

    monkeypatch.setattr(
        GovernanceDecisionStore,

        "get",

        lambda self, decision_id: None,
    )

    with pytest.raises(
        DecisionRegistrationError,
        match="Registered decision verification failed",
    ):

        make_decision_service(
            environment
        ).generate_and_register(
            get_candidate(
                environment,
                "UC01",
            ),

            ExperimentalVariant.B1,

            NOW,
        )

    connection, _, _ = environment

    assert GovernanceDecisionStore(
        connection
    ).count() == 0


def test_decision_registration_requires_transaction(
    environment,
):

    service = make_decision_service(
        environment
    )

    with pytest.raises(
        DecisionRegistrationError,
        match="active transaction",
    ):

        service.generate_and_register_in_transaction(
            get_candidate(
                environment,
                "UC01",
            ),

            ExperimentalVariant.B1,

            NOW,
        )


def test_decision_registration_caller_transaction_rollback(
    environment,
):

    connection, _, _ = environment

    service = make_decision_service(
        environment
    )

    with pytest.raises(
        RuntimeError,
        match="Caller aborted",
    ):

        with write_transaction(connection):

            result = (
                service.generate_and_register_in_transaction(
                    get_candidate(
                        environment,
                        "UC01",
                    ),

                    ExperimentalVariant.B1,

                    NOW,
                )
            )

            assert result.inserted

            raise RuntimeError(
                "Caller aborted"
            )

    assert GovernanceDecisionStore(
        connection
    ).count() == 0


@pytest.mark.parametrize(
    "replay_variant",
    list(ExperimentalVariant),
)
def test_decision_registration_committed_replay(
    environment,
    replay_variant,
):

    connection, _, _ = environment

    transition = get_transition(
        environment,
        "UC01",
        "COMPLETION",
    )

    event = RequestStore(
        connection
    ).feedback.get(
        transition.source_id,
        transition.event_id,
    )

    registered = make_decision_service(
        environment
    ).generate_and_register(
        transition,
        ExperimentalVariant.B1,
        NOW,
    )

    # Exercise the existing transactional coordinator with
    # the real decision factory as its revalidator.

    def revalidator(validation):

        with governance_evaluation_scope(
            connection,

            validation.transition,

            validation.policy_set,

            validation.configuration,

            validation.applied_at,
        ) as context:

            return construct_governance_decision(
                context
            )

    coordinator = CommitCoordinator(
        connection,

        policy_provider=provide_policy,

        configuration_provider=provide_configuration,

        revalidator=revalidator,
    )

    committed = coordinator.commit(
        transition=transition,

        event=event,

        decision_id=registered.decision.decision_id,

        applied_at=NOW,
    )

    assert committed.record.status.value == "COMMITTED"

    def unavailable(*args):

        raise AssertionError(
            "Historical replay must not request active policy."
        )

    service = make_decision_service(
        environment,

        policy_provider=unavailable,

        configuration_provider=unavailable,
    )

    if replay_variant == ExperimentalVariant.P1:

        with pytest.raises(
            DecisionRegistrationError,
            match="different experimental variant",
        ):

            service.generate_and_register(
                transition,

                replay_variant,

                NOW + timedelta(seconds=1),
            )

    else:

        replay = service.generate_and_register(
            transition,

            replay_variant,

            NOW + timedelta(seconds=1),
        )

        assert (
            replay.status

            == DecisionRegistrationStatus.COMMITTED_REPLAY
        )

        assert replay.decision is None

        assert replay.inserted is False

        assert (
            replay.committed_replay.status.value

            == "EXACT_REPLAY"
        )

    assert GovernanceDecisionStore(
        connection
    ).count() == 1

    state = DigitalTwinStateStore(
        connection
    ).get_current(
        transition.patient_id,
        transition.domain_id,
    )

    assert state.state_version == 2

    assert state.engagement.completed_activities == 1

    assert state.engagement.engagement_points == 20


# Governance processing failure auditing.

from pydantic import ValidationError

from sa_dtag.governance import decision_service

from sa_dtag.governance.processing_failure import (
    DecisionFailureAuditError,
)

from sa_dtag.governance.registry_resolution import (
    RegistryResolutionError,
)

from sa_dtag.persistence.execution_store import AuditStore

from sa_dtag.schemas.governance import FailureStage


def failure_audits(environment):

    connection, _, _ = environment

    ids = connection.execute(
        "SELECT audit_id FROM audit_records "
        "ORDER BY audit_id"
    ).fetchall()

    store = AuditStore(connection)

    return [
        store.get(row[0])

        for row in ids
    ]


def assert_no_protected_operations(environment):

    connection, _, _ = environment

    for table in (
        "governance_decisions",

        "execution_records",

        "committed_transitions",
    ):

        count = connection.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]

        assert count == 0


def unavailable_provider(*args):

    raise RuntimeError(
        "Simulated policy provider failure"
    )


@pytest.mark.parametrize(
    "scenario, expected_stage, reason",
    [
        (
            "missing_request",

            FailureStage.INGESTION,

            "REQUEST_CONTEXT_FAILURE",
        ),

        (
            "policy",

            FailureStage.POLICY_RESOLUTION,

            "POLICY_CONFIGURATION_FAILURE",
        ),

        (
            "evaluation",

            FailureStage.GOVERNANCE_EVALUATION,

            "GOVERNANCE_EVALUATION_FAILURE",
        ),

        (
            "registry",

            FailureStage.REGISTRY_RESOLUTION,

            "REGISTRY_RESOLUTION_FAILURE",
        ),
    ],
)
def test_governance_failure_audit_stage(
    environment,
    monkeypatch,
    scenario,
    expected_stage,
    reason,
):

    candidate = get_candidate(
        environment,
        "UC01",
    )

    service = make_decision_service(
        environment
    )

    if scenario == "missing_request":

        candidate = candidate.model_copy(
            update={
                "candidate_id":
                    "MISSING-CANDIDATE-001",
            }
        )

    elif scenario == "policy":

        service = make_decision_service(
            environment,

            policy_provider=unavailable_provider,
        )

    elif scenario == "evaluation":

        def fail(context):

            raise RuntimeError(
                "Simulated internal evaluation failure"
            )

        monkeypatch.setattr(
            decision_service,

            "construct_governance_decision",

            fail,
        )

    else:

        def fail(context):

            try:

                raise RegistryResolutionError(
                    "Simulated registry corruption"
                )

            except RegistryResolutionError as error:

                raise RuntimeError(
                    "Evaluation failed"
                ) from error

        monkeypatch.setattr(
            decision_service,

            "construct_governance_decision",

            fail,
        )

    with pytest.raises(Exception):

        service.generate_and_register(
            candidate,

            ExperimentalVariant.B1,

            NOW,
        )

    audits = failure_audits(
        environment
    )

    assert len(audits) == 1

    audit = audits[0]

    assert audit.category.value == "PROCESSING_FAILURE"

    assert audit.details.stage == expected_stage

    assert audit.details.reason_code == reason

    assert audit.direction == Direction.OUTBOUND

    assert audit.request_id == candidate.candidate_id

    assert audit.occurred_at == NOW

    assert audit.decision_id is None

    assert audit.execution_id is None

    assert "Simulated" not in audit.model_dump_json()

    assert_no_protected_operations(environment)


def test_governance_failure_audit_after_rollback(
    environment,
    monkeypatch,
):

    original = (
        GovernanceDecisionStore.register_in_transaction
    )

    def fail_after_insert(self, decision):

        original(
            self,
            decision,
        )

        raise RuntimeError(
            "Simulated persistence failure after insert"
        )

    monkeypatch.setattr(
        GovernanceDecisionStore,

        "register_in_transaction",

        fail_after_insert,
    )

    with pytest.raises(
        RuntimeError,

        match="Simulated persistence failure",
    ):

        make_decision_service(
            environment
        ).generate_and_register(
            get_transition(
                environment,
                "UC01",
            ),

            ExperimentalVariant.P1,

            NOW,
        )

    assert_no_protected_operations(environment)

    audits = failure_audits(
        environment
    )

    assert len(audits) == 1

    assert (
        audits[0].details.stage

        == FailureStage.DECISION_PERSISTENCE
    )

    assert (
        audits[0].details.reason_code

        == "DECISION_PERSISTENCE_FAILURE"
    )

    connection, _, _ = environment

    assert not connection.in_transaction


def test_governance_failure_audit_normal_rejection(
    environment,
):

    result = make_decision_service(
        environment
    ).generate_and_register(
        get_candidate(
            environment,
            "UC01",
            patient="P003",
        ),

        ExperimentalVariant.B1,

        NOW,
    )

    assert result.decision.outcome == OutboundDecision.REJECT

    assert failure_audits(environment) == []


def test_governance_failure_audit_normal_success(
    environment,
):

    result = make_decision_service(
        environment
    ).generate_and_register(
        get_candidate(
            environment,
            "UC01",
        ),

        ExperimentalVariant.B1,

        NOW,
    )

    assert result.decision.outcome == OutboundDecision.APPROVE

    assert failure_audits(environment) == []


def test_governance_failure_audit_deterministic_replay(
    environment,
):

    service = make_decision_service(
        environment,

        policy_provider=unavailable_provider,
    )

    candidate = get_candidate(
        environment,
        "UC01",
    )

    for _ in range(2):

        with pytest.raises(RuntimeError):

            service.generate_and_register(
                candidate,

                ExperimentalVariant.B1,

                NOW,
            )

    assert len(
        failure_audits(environment)
    ) == 1


def test_governance_failure_audit_variant_separation(
    environment,
):

    service = make_decision_service(
        environment,

        policy_provider=unavailable_provider,
    )

    candidate = get_candidate(
        environment,
        "UC01",
    )

    for variant in ExperimentalVariant:

        with pytest.raises(RuntimeError):

            service.generate_and_register(
                candidate,
                variant,
                NOW,
            )

    audits = failure_audits(environment)

    assert len(audits) == 2

    assert audits[0].audit_id != audits[1].audit_id


def test_governance_failure_audit_write_failure(
    environment,
    monkeypatch,
):

    original = AuditStore.record_processing_failure_in_transaction

    def fail(self, audit_id, failure):

        original(
            self,
            audit_id,
            failure,
        )

        raise RuntimeError(
            "Simulated audit persistence failure"
        )

    monkeypatch.setattr(
        AuditStore,

        "record_processing_failure_in_transaction",

        fail,
    )

    service = make_decision_service(
        environment,

        policy_provider=unavailable_provider,
    )

    with pytest.raises(
        DecisionFailureAuditError
    ) as captured:

        service.generate_and_register(
            get_candidate(
                environment,
                "UC01",
            ),

            ExperimentalVariant.B1,

            NOW,
        )

    assert "policy provider failure" in str(
        captured.value.processing_error
    )

    assert "audit persistence failure" in str(
        captured.value.audit_error
    )

    assert_no_protected_operations(environment)

    assert failure_audits(environment) == []


def test_governance_failure_audit_readback_failure(
    environment,
    monkeypatch,
):

    monkeypatch.setattr(
        AuditStore,

        "get",

        lambda self, audit_id: None,
    )

    service = make_decision_service(
        environment,

        policy_provider=unavailable_provider,
    )

    with pytest.raises(
        DecisionFailureAuditError
    ):

        service.generate_and_register(
            get_candidate(
                environment,
                "UC01",
            ),

            ExperimentalVariant.B1,

            NOW,
        )

    connection, _, _ = environment

    assert AuditStore(connection).count() == 0

    assert_no_protected_operations(environment)


def test_governance_failure_audit_caller_owned_transaction(
    environment,
):

    connection, _, _ = environment

    service = make_decision_service(
        environment,

        policy_provider=unavailable_provider,
    )

    with pytest.raises(RuntimeError):

        with write_transaction(connection):

            service.generate_and_register_in_transaction(
                get_candidate(
                    environment,
                    "UC01",
                ),

                ExperimentalVariant.B1,

                NOW,
            )

    assert failure_audits(environment) == []

    assert_no_protected_operations(environment)


def test_governance_failure_audit_invalid_timestamp(
    environment,
):

    with pytest.raises(
        DecisionFailureAuditError
    ) as captured:

        make_decision_service(
            environment
        ).generate_and_register(
            get_candidate(
                environment,
                "UC01",
            ),

            ExperimentalVariant.B1,

            NOW.replace(tzinfo=None),
        )

    assert isinstance(
        captured.value.processing_error,

        ValidationError,
    )

    assert failure_audits(environment) == []

    assert_no_protected_operations(environment)


def test_governance_failure_audit_unknown_request(
    environment,
):

    with pytest.raises(
        DecisionRegistrationError
    ):

        make_decision_service(
            environment
        ).generate_and_register(
            object(),

            ExperimentalVariant.B1,

            NOW,
        )

    audits = failure_audits(environment)

    assert len(audits) == 1

    assert audits[0].direction is None

    assert audits[0].request_id is None

    assert (
        audits[0].details.stage

        == FailureStage.INGESTION
    )


def test_governance_failure_audit_distinct_evaluation_times(
    environment,
):

    service = make_decision_service(
        environment,

        policy_provider=unavailable_provider,
    )

    candidate = get_candidate(
        environment,
        "UC01",
    )

    for offset in (0, 1):

        with pytest.raises(RuntimeError):

            service.generate_and_register(
                candidate,

                ExperimentalVariant.B1,

                NOW + timedelta(seconds=offset),
            )

    assert len(
        failure_audits(environment)
    ) == 2
