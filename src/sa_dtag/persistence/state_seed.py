"""Atomic initialization of synthetic digital twin states."""

import sqlite3

from pathlib import Path

from sa_dtag.persistence.database import write_transaction

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.persistence.state_store import (
    DigitalTwinStateStore,
    StateInitializationError,
)

from sa_dtag.simulation.validation import (
    validate_fixture_dataset,
)


def seed_initial_states(
    connection: sqlite3.Connection,
    repo_root: Path,
    dataset_dir: Path,
):
    """
    Initialize digital twins against the exact synthetic registry
    baseline.

    The registry fixtures must be initialized before this step.
    """

    _, bundle = validate_fixture_dataset(
        repo_root,
        dataset_dir,
    )

    registries = RegistryStore(connection)

    states = DigitalTwinStateStore(connection)

    registry_groups = (
        (
            registries.sources,
            bundle["sources.json"],
            "source_id",
        ),
        (
            registries.evidence,
            bundle["evidence.json"],
            "evidence_id",
        ),
        (
            registries.verification,
            bundle["verification.json"],
            "verification_id",
        ),
        (
            registries.authorizations,
            bundle["authorizations.json"],
            "authorization_id",
        ),
    )

    inserted = 0
    replayed = 0

    with write_transaction(connection):

        for registry, records, identifier in registry_groups:

            if registry.count_versions() != len(records):
                raise StateInitializationError(
                    f"Registry baseline count mismatch: "
                    f"{identifier}"
                )

            for expected in records:

                record_id = getattr(
                    expected,
                    identifier,
                )

                actual = registry.get_latest(record_id)

                if actual != expected:
                    raise StateInitializationError(
                        f"Registry baseline record mismatch: "
                        f"{record_id}"
                    )

        for state in bundle["initial_states.json"]:

            if states.initialize_in_transaction(state):
                inserted += 1
            else:
                replayed += 1

    return {
        "inserted": inserted,
        "replayed": replayed,
    }
