"""Atomic initialization of synthetic SA-DTAG registry fixtures."""

import sqlite3

from pathlib import Path

from sa_dtag.persistence.database import write_transaction

from sa_dtag.persistence.registries import RegistryStore

from sa_dtag.simulation.validation import (
    validate_fixture_dataset,
)


def seed_registry_fixtures(
    connection: sqlite3.Connection,
    repo_root: Path,
    dataset_dir: Path,
):
    """
    Import validated synthetic registry records atomically.

    Exact replays are permitted. Existing records are not reset
    or overwritten.
    """

    _, bundle = validate_fixture_dataset(
        repo_root,
        dataset_dir,
    )

    store = RegistryStore(connection)

    registry_groups = (
        (
            "sources",
            store.sources,
            bundle["sources.json"],
        ),
        (
            "evidence",
            store.evidence,
            bundle["evidence.json"],
        ),
        (
            "verification",
            store.verification,
            bundle["verification.json"],
        ),
        (
            "authorizations",
            store.authorizations,
            bundle["authorizations.json"],
        ),
    )

    report = {}

    with write_transaction(connection):

        for name, registry, records in registry_groups:

            inserted = 0
            replayed = 0

            for record in records:

                if registry.append_in_transaction(record):
                    inserted += 1
                else:
                    replayed += 1

            report[name] = {
                "inserted": inserted,
                "replayed": replayed,
            }

    return report
