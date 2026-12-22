"""Formative integration tests for the persistence workflow."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier

import pytest

from pydantic import ValidationError

from sa_dtag.governance.bindings import (
    build_request_binding_fields,
)

from sa_dtag.persistence.commit_coordinator import (
    CommitCoordinator,
)

from sa_dtag.persistence.commit_store import (
    CommittedTransitionStore,
)

from sa_dtag.persistence.database import database_connection

from sa_dtag.persistence.decision_store import (
    GovernanceDecisionStore,
)

from sa_dtag.persistence.execution_store import (
    AuditStore,
    ExecutionStore,
)

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.registry_seed import (
    seed_registry_fixtures,
)

from sa_dtag.persistence.request_store import RequestStore

from sa_dtag.persistence.state_seed import seed_initial_states

from sa_dtag.persistence.state_store import (
    DigitalTwinStateStore,
    StateVersionConflictError,
)

from sa_dtag.schemas.authority import SourceStatus

from sa_dtag.schemas.common import (
    Direction,
    InboundDecision,
    PolicyEffect,
    TruthValue,
)

from sa_dtag.schemas.governance import (
    DecisionBinding,
    ExecutionStatus,
    ExperimentalVariant,
    InboundDecisionRecord,
    LogicalPolicyID,
    PolicyDirection,
    PolicyEvaluationRecord,
    PolicyRule,
    PolicySet,
    RegistryBinding,
    RegistryKind,
)

from sa_dtag.schemas.requests import contract_digest

from sa_dtag.simulation.configuration import (
    load_domain_configuration,
)

from sa_dtag.simulation.fixtures import (
    SIMULATION_TIME,
    generate_fixture_bundle,
)


ROOT = Path(__file__).resolve().parents[2]

DATASET = ROOT / "datasets/synthetic/generated/v1"


@pytest.fixture(scope="module")
def bundle():

    return generate_fixture_bundle(ROOT)


def initialize_database(path):

    with database_connection(path) as connection:

        initialize_schema(connection)

        seed_registry_fixtures(
            connection,
            ROOT,
            DATASET,
        )

        seed_initial_states(
            connection,
            ROOT,
            DATASET,
        )


def make_policy(variant):

    rule = None

    for policy_id in LogicalPolicyID:

        try:

            rule = PolicyRule(
                rule_id="INTEGRATION-TEST-RULE",
                policy_id=policy_id,
                policy_version="v1",
                direction=PolicyDirection.INBOUND,
                applicability_key="TEST_APPLICABLE",
                condition_key="TEST_PERMIT",
                effect=PolicyEffect.PERMIT,
                reason_code="TEST_PERMIT",
            )

            break

        except ValidationError:

            continue

    assert rule is not None

    return PolicySet(
        policy_set_id=f"TEST-{variant.value}-POLICY-SET",
        policy_set_version="v1",
        variant=variant,
        rules=(rule,),
    )


def configuration(domain_id):

    return load_domain_configuration(
        ROOT / f"configs/domains/{domain_id.lower()}.yaml",
        ROOT / "configs/domains/shared_feedback_v1.yaml",
    )


def controlled_revalidator(context):
    """
    Formative test substitute.

    This is not the implemented B1 or P1 policy engine.
    """

    return context.decision.model_copy(
        update={
            "evaluated_at": context.applied_at,
            "valid_until": (
                context.applied_at
                + timedelta(minutes=15)
            ),
        }
    )


def coordinator(
    connection,
    policy,
    revalidator=controlled_revalidator,
):

    return CommitCoordinator(
        connection=connection,
        policy_provider=lambda variant, domain_id: policy,
        configuration_provider=configuration,
        revalidator=revalidator,
    )


def registry_reference(
    kind,
    identifier,
    record,
):

    return RegistryBinding(
        registry=kind,
        record_id=getattr(record, identifier),
        record_version=record.record_version,
        record_sha256=contract_digest(record),
    )


def prepare_request(
    connection,
    bundle,
    policy,
    domain_id,
    kind,
):

    event = next(
        item
        for item in bundle["feedback_events.json"]
        if item.domain_id == domain_id
        and str(item.kind) == kind
    )

    transition = next(
        item
        for item in bundle["state_transitions.json"]
        if item.event_id == event.event_id
    )

    requests = RequestStore(connection)

    requests.feedback.append(event)

    requests.transitions.append(transition)

    registries = RegistryStore(connection)

    source = registries.sources.get_latest(
        event.source_id
    )

    references = [
        registry_reference(
            RegistryKind.SOURCE,
            "source_id",
            source,
        ),
    ]

    if kind == "OBSERVATION_REPORTED":

        authorization = (
            registries.authorizations.get_latest(
                event.claims.authorization_id
            )
        )

        evidence = registries.evidence.get_latest(
            event.claims.evidence_id
        )

        verification = (
            registries.verification.get_latest(
                event.claims.verification_id
            )
        )

        issuer = registries.sources.get_latest(
            authorization.issuer_source_id
        )

        verifier = registries.sources.get_latest(
            verification.verifier_source_id
        )

        references.extend([
            registry_reference(
                RegistryKind.AUTHORIZATION,
                "authorization_id",
                authorization,
            ),
            registry_reference(
                RegistryKind.EVIDENCE,
                "evidence_id",
                evidence,
            ),
            registry_reference(
                RegistryKind.VERIFICATION,
                "verification_id",
                verification,
            ),
            registry_reference(
                RegistryKind.SOURCE,
                "source_id",
                issuer,
            ),
            registry_reference(
                RegistryKind.SOURCE,
                "source_id",
                verifier,
            ),
        ])

    binding = DecisionBinding(
        **build_request_binding_fields(
            transition,
            event,
        ),
        variant=policy.variant,
        policy_set_id=policy.policy_set_id,
        policy_set_version=policy.policy_set_version,
        policy_set_sha256=contract_digest(policy),
        registry_bindings=tuple(references),
    )

    evaluation = PolicyEvaluationRecord(
        rule_id=policy.rules[0].rule_id,
        policy_id=policy.rules[0].policy_id,
        policy_version=policy.rules[0].policy_version,
        effect=PolicyEffect.PERMIT,
        applicability=TruthValue.TRUE,
        condition_result=TruthValue.TRUE,
        reason_code="TEST_AUTHORIZED",
    )

    decision = InboundDecisionRecord(
        decision_id=(
            f"TEST-DECISION-{transition.transition_id}"
        ),
        direction=Direction.INBOUND,
        outcome=InboundDecision.AUTHORIZE_UPDATE,
        binding=binding,
        evaluated_at=SIMULATION_TIME,
        valid_until=(
            SIMULATION_TIME
            + timedelta(minutes=15)
        ),
        reason_codes=("TEST_AUTHORIZED",),
        policy_evaluations=(evaluation,),
    )

    GovernanceDecisionStore(connection).register(
        decision
    )

    return transition, event, decision


def commit_prepared(
    connection,
    policy,
    prepared,
):

    transition, event, decision = prepared

    return coordinator(
        connection,
        policy,
    ).commit(
        transition,
        event,
        decision.decision_id,
        SIMULATION_TIME,
    )


def assert_one_commit(connection):

    states = DigitalTwinStateStore(connection)

    assert states.count_current_states() == 8

    assert states.count_state_versions() == 9

    assert ExecutionStore(connection).count() == 1

    assert AuditStore(connection).count() == 1

    assert CommittedTransitionStore(
        connection
    ).count() == 1

    assert not connection.execute(
        "PRAGMA foreign_key_check"
    ).fetchall()


def test_equivalent_initial_databases(
    tmp_path,
    bundle,
):

    first_path = tmp_path / "b1.sqlite3"

    second_path = tmp_path / "p1.sqlite3"

    initialize_database(first_path)

    initialize_database(second_path)

    with database_connection(first_path) as first:

        with database_connection(second_path) as second:

            first_states = DigitalTwinStateStore(first)

            second_states = DigitalTwinStateStore(second)

            for expected in bundle["initial_states.json"]:

                assert first_states.get_current(
                    expected.patient_id,
                    expected.domain_id,
                ) == expected

                assert second_states.get_current(
                    expected.patient_id,
                    expected.domain_id,
                ) == expected

            first_registries = RegistryStore(first)

            second_registries = RegistryStore(second)

            groups = (
                (
                    "sources",
                    "sources.json",
                    "source_id",
                ),
                (
                    "evidence",
                    "evidence.json",
                    "evidence_id",
                ),
                (
                    "verification",
                    "verification.json",
                    "verification_id",
                ),
                (
                    "authorizations",
                    "authorizations.json",
                    "authorization_id",
                ),
            )

            for name, filename, identifier in groups:

                first_registry = getattr(
                    first_registries,
                    name,
                )

                second_registry = getattr(
                    second_registries,
                    name,
                )

                for expected in bundle[filename]:

                    record_id = getattr(
                        expected,
                        identifier,
                    )

                    assert first_registry.get_latest(
                        record_id
                    ) == expected

                    assert second_registry.get_latest(
                        record_id
                    ) == expected

            assert CommittedTransitionStore(
                first
            ).count() == 0

            assert CommittedTransitionStore(
                second
            ).count() == 0


@pytest.mark.parametrize(
    "domain_id",
    ["UC01", "UC02"],
)
@pytest.mark.parametrize(
    "variant",
    [
        ExperimentalVariant.B1,
        ExperimentalVariant.P1,
    ],
)
def test_completion_workflow_across_domains_and_variants(
    tmp_path,
    bundle,
    domain_id,
    variant,
):

    path = tmp_path / f"{domain_id}-{variant.value}.sqlite3"

    initialize_database(path)

    policy = make_policy(variant)

    with database_connection(path) as connection:

        prepared = prepare_request(
            connection,
            bundle,
            policy,
            domain_id,
            "ACTIVITY_COMPLETION",
        )

        result = commit_prepared(
            connection,
            policy,
            prepared,
        )

        assert result.record.status == (
            ExecutionStatus.COMMITTED
        )

        assert not result.replayed

        state = DigitalTwinStateStore(
            connection
        ).get_current(
            f"{domain_id}-P001",
            domain_id,
        )

        assert state.state_version == 2

        assert state.engagement.completed_activities == 1

        assert state.engagement.engagement_points == 20

        assert not state.clinical_relevant.observations

        assert_one_commit(connection)


@pytest.mark.parametrize(
    "domain_id",
    ["UC01", "UC02"],
)
def test_observation_workflow_across_domains(
    tmp_path,
    bundle,
    domain_id,
):

    path = tmp_path / f"{domain_id}-observation.sqlite3"

    initialize_database(path)

    policy = make_policy(
        ExperimentalVariant.P1
    )

    with database_connection(path) as connection:

        prepared = prepare_request(
            connection,
            bundle,
            policy,
            domain_id,
            "OBSERVATION_REPORTED",
        )

        result = commit_prepared(
            connection,
            policy,
            prepared,
        )

        assert result.record.status == (
            ExecutionStatus.COMMITTED
        )

        state = DigitalTwinStateStore(
            connection
        ).get_current(
            f"{domain_id}-P001",
            domain_id,
        )

        assert state.state_version == 2

        assert len(
            state.clinical_relevant.observations
        ) == 1

        assert state.engagement.engagement_points == 0

        assert_one_commit(connection)


def test_historical_replay_after_reconnection(
    tmp_path,
    bundle,
):

    path = tmp_path / "reconnect.sqlite3"

    initialize_database(path)

    policy = make_policy(
        ExperimentalVariant.P1
    )

    with database_connection(path) as connection:

        prepared = prepare_request(
            connection,
            bundle,
            policy,
            "UC01",
            "ACTIVITY_COMPLETION",
        )

        first = commit_prepared(
            connection,
            policy,
            prepared,
        )

    transition, event, decision = prepared

    with database_connection(path) as connection:

        sources = RegistryStore(connection).sources

        original = sources.get_latest(event.source_id)

        sources.append(
            original.model_copy(
                update={
                    "record_version": 2,
                    "status": SourceStatus.INACTIVE,
                }
            )
        )

        def must_not_revalidate(context):

            raise AssertionError(
                "Historical replay must not execute again"
            )

        replay = coordinator(
            connection,
            policy,
            revalidator=must_not_revalidate,
        ).commit(
            transition,
            event,
            decision.decision_id,
            SIMULATION_TIME + timedelta(hours=1),
        )

        assert replay.replayed is True

        assert replay.record == first.record

        assert_one_commit(connection)


def test_concurrent_identical_commits(
    tmp_path,
    bundle,
):

    path = tmp_path / "concurrent-replay.sqlite3"

    initialize_database(path)

    policy = make_policy(
        ExperimentalVariant.P1
    )

    with database_connection(path) as connection:

        prepared = prepare_request(
            connection,
            bundle,
            policy,
            "UC01",
            "ACTIVITY_COMPLETION",
        )

    barrier = Barrier(2)

    def worker():

        with database_connection(path) as connection:

            barrier.wait(timeout=10)

            return commit_prepared(
                connection,
                policy,
                prepared,
            )

    with ThreadPoolExecutor(max_workers=2) as executor:

        first_future = executor.submit(worker)

        second_future = executor.submit(worker)

        results = [
            first_future.result(timeout=20),
            second_future.result(timeout=20),
        ]

    assert sorted(
        result.replayed
        for result in results
    ) == [False, True]

    assert results[0].record == results[1].record

    with database_connection(path) as connection:

        assert_one_commit(connection)


def test_concurrent_competing_state_transitions(
    tmp_path,
    bundle,
):

    path = tmp_path / "concurrent-state.sqlite3"

    initialize_database(path)

    policy = make_policy(
        ExperimentalVariant.P1
    )

    with database_connection(path) as connection:

        completion = prepare_request(
            connection,
            bundle,
            policy,
            "UC01",
            "ACTIVITY_COMPLETION",
        )

        observation = prepare_request(
            connection,
            bundle,
            policy,
            "UC01",
            "OBSERVATION_REPORTED",
        )

    barrier = Barrier(2)

    def worker(prepared):

        with database_connection(path) as connection:

            barrier.wait(timeout=10)

            try:

                result = commit_prepared(
                    connection,
                    policy,
                    prepared,
                )

                return result.record.status.value

            except StateVersionConflictError:

                return "STALE"

    with ThreadPoolExecutor(max_workers=2) as executor:

        first_future = executor.submit(
            worker,
            completion,
        )

        second_future = executor.submit(
            worker,
            observation,
        )

        results = [
            first_future.result(timeout=20),
            second_future.result(timeout=20),
        ]

    assert sorted(results) == [
        "COMMITTED",
        "STALE",
    ]

    with database_connection(path) as connection:

        assert_one_commit(connection)

        state = DigitalTwinStateStore(
            connection
        ).get_current(
            "UC01-P001",
            "UC01",
        )

        assert state.state_version == 2


def test_failed_transaction_can_retry_cleanly(
    tmp_path,
    bundle,
    monkeypatch,
):

    path = tmp_path / "retry.sqlite3"

    initialize_database(path)

    policy = make_policy(
        ExperimentalVariant.P1
    )

    with database_connection(path) as connection:

        prepared = prepare_request(
            connection,
            bundle,
            policy,
            "UC01",
            "ACTIVITY_COMPLETION",
        )

        def fail(*args, **kwargs):

            raise RuntimeError(
                "simulated integration failure"
            )

        with monkeypatch.context() as patch:

            patch.setattr(
                AuditStore,
                "record_execution_in_transaction",
                fail,
            )

            with pytest.raises(
                RuntimeError,
                match="simulated integration failure",
            ):

                commit_prepared(
                    connection,
                    policy,
                    prepared,
                )

        assert DigitalTwinStateStore(
            connection
        ).count_state_versions() == 8

        assert ExecutionStore(connection).count() == 0

        assert AuditStore(connection).count() == 0

        assert CommittedTransitionStore(
            connection
        ).count() == 0

        retry = commit_prepared(
            connection,
            policy,
            prepared,
        )

        assert retry.replayed is False

        assert retry.record.status == (
            ExecutionStatus.COMMITTED
        )

        assert_one_commit(connection)


def test_variant_database_mutation_isolation(
    tmp_path,
    bundle,
):

    b1_path = tmp_path / "isolated-b1.sqlite3"

    p1_path = tmp_path / "isolated-p1.sqlite3"

    initialize_database(b1_path)

    initialize_database(p1_path)

    b1_policy = make_policy(
        ExperimentalVariant.B1
    )

    with database_connection(b1_path) as b1:

        prepared = prepare_request(
            b1,
            bundle,
            b1_policy,
            "UC01",
            "ACTIVITY_COMPLETION",
        )

        commit_prepared(
            b1,
            b1_policy,
            prepared,
        )

        assert_one_commit(b1)

        source_id = prepared[1].source_id

        registry = RegistryStore(b1)

        source = registry.sources.get_latest(
            source_id
        )

        registry.sources.append(
            source.model_copy(
                update={
                    "record_version": 2,
                    "status": SourceStatus.INACTIVE,
                }
            )
        )

    with database_connection(p1_path) as p1:

        state = DigitalTwinStateStore(
            p1
        ).get_current(
            "UC01-P001",
            "UC01",
        )

        assert state.state_version == 1

        assert state.engagement.engagement_points == 0

        assert CommittedTransitionStore(p1).count() == 0

        assert ExecutionStore(p1).count() == 0

        assert AuditStore(p1).count() == 0

        source = RegistryStore(p1).sources.get_latest(
            source_id
        )

        assert source.record_version == 1

        assert source.status == SourceStatus.ACTIVE
