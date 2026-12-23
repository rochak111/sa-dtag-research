"""Isolated synthetic fixture preparation for experimental evaluation."""

import hashlib

from contextlib import contextmanager
from pathlib import Path

from sa_dtag.persistence.database import (
    database_connection,
    write_transaction,
)

from sa_dtag.persistence.migrations import initialize_schema

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.state_store import DigitalTwinStateStore

from sa_dtag.schemas.authority import (
    AuthorizationRecord,
    EvidenceRecord,
    SHA256Digest,
    SourceRecord,
    VerificationRecord,
)

from sa_dtag.schemas.common import BaseContract

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    RecommendationCandidate,
    StateTransition,
    contract_digest,
)

from sa_dtag.schemas.state import DigitalTwinState

from sa_dtag.simulation.validation import validate_fixture_dataset


BASELINE_DATASET = Path(
    "datasets/synthetic/generated/v1"
)

BASELINE_MANIFEST_SHA256 = (
    "670cca4298b6b4b3318dd4c23bbfe0ec971197c92554a5cddc889e7b1f9c8415"
)


class ExperimentalFixtureError(RuntimeError):
    """Experimental fixture preparation failed."""


class ExperimentalSeed(BaseContract):
    """Initial registry and state records for an isolated experiment."""

    baseline_manifest_sha256: SHA256Digest

    states: tuple[DigitalTwinState, ...]

    sources: tuple[SourceRecord, ...]

    authorizations: tuple[AuthorizationRecord, ...]

    evidence: tuple[EvidenceRecord, ...]

    verification: tuple[VerificationRecord, ...]

    def state_for(
        self,
        patient_id: str,
        domain_id: str,
    ) -> DigitalTwinState:

        matches = tuple(
            state
            for state in self.states
            if state.patient_id == patient_id
            and state.domain_id == domain_id
        )

        if len(matches) != 1:

            raise ExperimentalFixtureError(
                "Expected exactly one initial state"
            )

        return matches[0]

    @property
    def seed_sha256(self) -> str:

        return contract_digest(self)


class DevelopmentFixtureInputs(BaseContract):
    """Validated development records available to fixture builders."""

    seed: ExperimentalSeed

    candidates: tuple[RecommendationCandidate, ...]

    events: tuple[FeedbackEvent, ...]

    transitions: tuple[StateTransition, ...]


def validated_replace(record, **updates):
    """
    Construct a modified contract and repeat schema validation.

    The original record is not changed.
    """

    fields = record.model_dump(mode="python")

    fields.update(updates)

    return type(record).model_validate(fields)


def load_development_inputs(
    repo_root: Path,
) -> DevelopmentFixtureInputs:

    repo_root = Path(repo_root)

    dataset_dir = repo_root / BASELINE_DATASET

    manifest_path = dataset_dir / "manifest.json"

    digest = hashlib.sha256(
        manifest_path.read_bytes()
    ).hexdigest()

    if digest != BASELINE_MANIFEST_SHA256:

        raise ExperimentalFixtureError(
            "Development dataset manifest differs "
            "from the prototype checkpoint"
        )

    _, bundle = validate_fixture_dataset(
        repo_root,
        dataset_dir,
    )

    seed = ExperimentalSeed(
        baseline_manifest_sha256=digest,

        states=tuple(bundle["initial_states.json"]),

        sources=tuple(bundle["sources.json"]),

        authorizations=tuple(
            bundle["authorizations.json"]
        ),

        evidence=tuple(bundle["evidence.json"]),

        verification=tuple(
            bundle["verification.json"]
        ),
    )

    return DevelopmentFixtureInputs(
        seed=seed,

        candidates=tuple(
            bundle["recommendations.json"]
        ),

        events=tuple(
            bundle["feedback_events.json"]
        ),

        transitions=tuple(
            bundle["state_transitions.json"]
        ),
    )


def replace_initial_state(
    seed: ExperimentalSeed,
    state: DigitalTwinState,
) -> ExperimentalSeed:
    """Replace one trusted initial state in a new fixture seed."""

    seed.state_for(
        state.patient_id,
        state.domain_id,
    )

    states = tuple(
        state
        if previous.patient_id == state.patient_id
        and previous.domain_id == state.domain_id
        else previous

        for previous in seed.states
    )

    return validated_replace(
        seed,
        states=states,
    )


def seed_experimental_database(
    connection,
    seed: ExperimentalSeed,
):
    """
    Initialize registry histories and states atomically.

    Scenario-specific registry records must satisfy their
    data contracts and sequential version requirements.

    Request records remain unregistered until the scenario
    harness explicitly submits them.

    Deliberate contextual inconsistencies in experimental
    inputs are not repaired by the fixture initializer.
    """

    seed = ExperimentalSeed.model_validate(
        seed.model_dump(mode="python")
    )

    if (
        seed.baseline_manifest_sha256
        != BASELINE_MANIFEST_SHA256
    ):

        raise ExperimentalFixtureError(
            "Unexpected experimental seed provenance"
        )

    registries = RegistryStore(connection)

    states = DigitalTwinStateStore(connection)

    registry_groups = (
        (registries.sources, seed.sources),
        (registries.evidence, seed.evidence),
        (registries.verification, seed.verification),
        (
            registries.authorizations,
            seed.authorizations,
        ),
    )

    empty_tables = (
        "recommendation_candidates",
        "feedback_events",
        "state_transition_requests",
        "governance_decisions",
        "execution_records",
        "committed_transitions",
        "audit_records",
    )

    with write_transaction(connection):

        if (
            states.count_current_states()
            or states.count_state_versions()
            or any(
                repository.count_versions()
                for repository, _ in registry_groups
            )
        ):

            raise ExperimentalFixtureError(
                "Experimental initialization requires "
                "an empty database"
            )

        for table in empty_tables:

            count = connection.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]

            if count:

                raise ExperimentalFixtureError(
                    f"Existing experimental records: {table}"
                )

        for repository, records in registry_groups:

            for record in records:

                if not repository.append_in_transaction(
                    record
                ):

                    raise ExperimentalFixtureError(
                        "Duplicate registry seed record"
                    )

        for state in seed.states:

            if not states.initialize_in_transaction(
                state
            ):

                raise ExperimentalFixtureError(
                    "Duplicate initial state"
                )


@contextmanager
def experimental_database(
    database_path: Path,
    seed: ExperimentalSeed,
):
    """
    Create a dedicated database and initialize its seed.

    Existing files are never overwritten or reused.

    A failed initialization leaves its database available
    for inspection rather than silently replacing it.
    """

    database_path = Path(database_path).resolve()

    database_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    # Exclusive reservation rejects existing paths.
    with database_path.open("xb"):
        pass

    with database_connection(
        database_path
    ) as connection:

        initialize_schema(connection)

        seed_experimental_database(
            connection,
            seed,
        )

        yield connection
