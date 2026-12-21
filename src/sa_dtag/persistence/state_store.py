"""Versioned digital twin state persistence for SA-DTAG."""

import json
import sqlite3

from pydantic import ValidationError

from sa_dtag.schemas.requests import contract_digest

from sa_dtag.schemas.state import (
    AdmissionOrigin,
    DigitalTwinState,
)

from sa_dtag.persistence.database import (
    TransactionError,
    write_transaction,
)


class StatePersistenceError(RuntimeError):
    """Base exception for digital twin persistence errors."""


class StateInitializationError(StatePersistenceError):
    """An invalid initial state was supplied."""


class StateConflictError(StatePersistenceError):
    """An existing initial state contains different content."""


class StateIntegrityError(StatePersistenceError):
    """Persisted digital twin state is inconsistent."""


class StateNotFoundError(StatePersistenceError):
    """The requested digital twin does not exist."""


class StateVersionConflictError(StatePersistenceError):
    """The expected state version does not match the current state."""

    def __init__(
        self,
        patient_id: str,
        domain_id: str,
        expected_version: int,
        current_version: int,
    ):
        self.patient_id = patient_id
        self.domain_id = domain_id
        self.expected_version = expected_version
        self.current_version = current_version

        super().__init__(
            f"State version mismatch: "
            f"{patient_id}/{domain_id}; "
            f"expected={expected_version}, "
            f"current={current_version}"
        )


class DigitalTwinStateStore:
    """
    Persistence repository for digital twin state snapshots.

    This component supports initialization and read operations.
    Protected state updates require a separate coordinated
    governance and execution transaction.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
    ):
        self.connection = connection

    @staticmethod
    def _validate_version(version: int):
        if type(version) is not int or version < 1:
            raise ValueError(
                "State version must be a positive integer"
            )

    @staticmethod
    def _validate_initial_state(
        state: DigitalTwinState,
    ) -> DigitalTwinState:

        if not isinstance(state, DigitalTwinState):
            raise TypeError(
                "Expected a DigitalTwinState record"
            )

        validated = DigitalTwinState.model_validate(
            state.model_dump(mode="json")
        )

        if (
            validated.state_version != 1
            or validated.last_transition_id is not None
        ):
            raise StateInitializationError(
                "Initial state must use version 1 "
                "without a committed transition reference"
            )

        references = (
            validated.clinical_relevant.observations
            + validated.clinical_relevant.permissions
            + validated.clinical_relevant.restrictions
        )

        for reference in references:
            if (
                reference.origin
                != AdmissionOrigin.INITIAL_FIXTURE
                or reference.decision_id is not None
            ):
                raise StateInitializationError(
                    "Initial state cannot claim a governed transition"
                )

        return validated

    @staticmethod
    def _decode_state(
        row: sqlite3.Row,
    ) -> DigitalTwinState:

        try:
            state = DigitalTwinState.model_validate_json(
                row["state_json"]
            )

        except (ValidationError, ValueError, TypeError) as exc:
            raise StateIntegrityError(
                "Stored digital twin schema validation failed"
            ) from exc

        if (
            state.patient_id != row["patient_id"]
            or state.domain_id != row["domain_id"]
            or state.state_version != row["state_version"]
        ):
            raise StateIntegrityError(
                "Stored digital twin metadata mismatch"
            )

        if (
            contract_digest(state)
            != row["state_sha256"]
        ):
            raise StateIntegrityError(
                "Stored digital twin digest mismatch"
            )

        return state

    def history(
        self,
        patient_id: str,
        domain_id: str,
    ) -> tuple[DigitalTwinState, ...]:
        """
        Retrieve and validate the complete state history.

        The current pointer and snapshots are read together
        using a single database statement.
        """

        rows = self.connection.execute(
            """
            SELECT
                s.patient_id,
                s.domain_id,
                s.state_version,
                s.state_sha256,
                s.state_json,
                c.state_version AS current_version

            FROM (
                SELECT
                    ? AS patient_id,
                    ? AS domain_id
            ) AS identity

            LEFT JOIN digital_twin_current AS c
                ON c.patient_id = identity.patient_id
                AND c.domain_id = identity.domain_id

            LEFT JOIN digital_twin_states AS s
                ON s.patient_id = identity.patient_id
                AND s.domain_id = identity.domain_id

            ORDER BY s.state_version
            """,
            (
                patient_id,
                domain_id,
            ),
        ).fetchall()

        first = rows[0]

        current_version = first["current_version"]

        if first["state_version"] is None:

            if current_version is not None:
                raise StateIntegrityError(
                    "Current state pointer references a missing snapshot"
                )

            return ()

        if current_version is None:
            raise StateIntegrityError(
                "Missing current state pointer"
            )

        states = []

        for expected_version, row in enumerate(
            rows,
            start=1,
        ):
            if row["state_version"] != expected_version:
                raise StateIntegrityError(
                    "Digital twin state history contains a version gap"
                )

            states.append(
                self._decode_state(row)
            )

        if current_version != states[-1].state_version:
            raise StateIntegrityError(
                "Current state pointer does not reference "
                "the latest state version"
            )

        return tuple(states)

    def get_current(
        self,
        patient_id: str,
        domain_id: str,
    ) -> DigitalTwinState | None:

        states = self.history(
            patient_id,
            domain_id,
        )

        if not states:
            return None

        return states[-1]

    def get_version(
        self,
        patient_id: str,
        domain_id: str,
        state_version: int,
    ) -> DigitalTwinState | None:

        self._validate_version(state_version)

        states = self.history(
            patient_id,
            domain_id,
        )

        if state_version > len(states):
            return None

        return states[state_version - 1]

    def require_current_version(
        self,
        patient_id: str,
        domain_id: str,
        expected_version: int,
    ) -> DigitalTwinState:
        """
        Retrieve the current state and enforce an expected version.

        For protected writes, this check must be performed inside
        the coordinated write transaction.
        """

        self._validate_version(expected_version)

        state = self.get_current(
            patient_id,
            domain_id,
        )

        if state is None:
            raise StateNotFoundError(
                f"Digital twin not found: "
                f"{patient_id}/{domain_id}"
            )

        if state.state_version != expected_version:
            raise StateVersionConflictError(
                patient_id=patient_id,
                domain_id=domain_id,
                expected_version=expected_version,
                current_version=state.state_version,
            )

        return state

    def initialize(
        self,
        state: DigitalTwinState,
    ) -> bool:
        """
        Initialize a digital twin from a trusted initial fixture.

        Returns True when inserted and False for an exact replay.
        """

        with write_transaction(self.connection):
            return self.initialize_in_transaction(state)

    def initialize_in_transaction(
        self,
        state: DigitalTwinState,
    ) -> bool:

        if not self.connection.in_transaction:
            raise TransactionError(
                "An active transaction is required"
            )

        validated = self._validate_initial_state(state)

        history = self.history(
            validated.patient_id,
            validated.domain_id,
        )

        digest = contract_digest(validated)

        if history:

            if contract_digest(history[0]) == digest:
                return False

            raise StateConflictError(
                f"Conflicting initial digital twin state: "
                f"{validated.patient_id}/{validated.domain_id}"
            )

        payload = json.dumps(
            validated.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )

        self.connection.execute(
            """
            INSERT INTO digital_twin_states (
                patient_id,
                domain_id,
                state_version,
                state_sha256,
                state_json
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                validated.patient_id,
                validated.domain_id,
                validated.state_version,
                digest,
                payload,
            ),
        )

        self.connection.execute(
            """
            INSERT INTO digital_twin_current (
                patient_id,
                domain_id,
                state_version
            )
            VALUES (?, ?, ?)
            """,
            (
                validated.patient_id,
                validated.domain_id,
                validated.state_version,
            ),
        )

        return True

    def count_current_states(self) -> int:

        return self.connection.execute(
            "SELECT COUNT(*) FROM digital_twin_current"
        ).fetchone()[0]

    def count_state_versions(self) -> int:

        return self.connection.execute(
            "SELECT COUNT(*) FROM digital_twin_states"
        ).fetchone()[0]
