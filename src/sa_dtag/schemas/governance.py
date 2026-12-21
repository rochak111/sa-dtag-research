"""Policy, governance decision and execution data contracts."""

from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    model_validator,
)

from sa_dtag.schemas.common import (
    BaseContract,
    Direction,
    Identifier,
    InboundDecision,
    OutboundDecision,
    PolicyEffect,
    StateVersion,
    TruthValue,
    UtcTimestamp,
)

from sa_dtag.schemas.authority import (
    OperationAction,
    SHA256Digest,
)

from sa_dtag.schemas.requests import StateTarget


class ExperimentalVariant(StrEnum):
    B1 = "B1"
    P1 = "P1"


class PolicyDirection(StrEnum):
    OUTBOUND = "OUTBOUND"
    INBOUND = "INBOUND"
    COMMON = "COMMON"


class LogicalPolicyID(StrEnum):

    OUT_001 = "POL-OUT-001"
    OUT_002 = "POL-OUT-002"
    OUT_003 = "POL-OUT-003"
    OUT_004 = "POL-OUT-004"
    OUT_005 = "POL-OUT-005"
    OUT_006 = "POL-OUT-006"

    IN_001 = "POL-IN-001"
    IN_002 = "POL-IN-002"
    IN_003 = "POL-IN-003"
    IN_004 = "POL-IN-004"
    IN_005 = "POL-IN-005"
    IN_006 = "POL-IN-006"
    IN_007 = "POL-IN-007"
    IN_008 = "POL-IN-008"
    IN_009 = "POL-IN-009"

    COM_001 = "POL-COM-001"
    COM_002 = "POL-COM-002"
    COM_003 = "POL-COM-003"
    COM_004 = "POL-COM-004"


class NonAuthorizingOutcome(StrEnum):
    REJECT = "REJECT"
    QUARANTINE = "QUARANTINE"
    DEFER = "DEFER"


class PolicyParameter(BaseContract):

    name: Identifier

    value: (
        StrictInt
        | StrictBool
        | StrictStr
        | tuple[Identifier, ...]
    )


class PolicyRule(BaseContract):
    """Executable rule belonging to a logical governance policy."""

    rule_id: Identifier
    policy_id: LogicalPolicyID
    policy_version: Identifier

    direction: PolicyDirection

    domain_id: Identifier | None = None
    action: OperationAction | None = None

    applicability_key: Identifier
    condition_key: Identifier

    effect: PolicyEffect

    mandatory_applicability: StrictBool = True

    failure_outcome: NonAuthorizingOutcome | None = None

    unknown_outcome: NonAuthorizingOutcome = (
        NonAuthorizingOutcome.DEFER
    )

    reason_code: Identifier

    parameters: tuple[PolicyParameter, ...] = ()

    @model_validator(mode="after")
    def validate_rule_definition(self) -> Self:

        expected_prefix = {
            PolicyDirection.OUTBOUND: "POL-OUT-",
            PolicyDirection.INBOUND: "POL-IN-",
            PolicyDirection.COMMON: "POL-COM-",
        }

        if not self.policy_id.value.startswith(
            expected_prefix[self.direction]
        ):
            raise ValueError(
                "Policy identifier and direction do not match."
            )

        if self.effect == PolicyEffect.REQUIRE:

            if self.failure_outcome is None:
                raise ValueError(
                    "A mandatory requirement needs a failure outcome."
                )

        elif self.failure_outcome is not None:
            raise ValueError(
                "Explicit failure outcomes apply to REQUIRE rules."
            )

        if self.direction != PolicyDirection.INBOUND:

            outcomes = (
                self.failure_outcome,
                self.unknown_outcome,
            )

            if NonAuthorizingOutcome.QUARANTINE in outcomes:
                raise ValueError(
                    "Quarantine is specific to inbound governance."
                )

        if (
            self.direction == PolicyDirection.OUTBOUND
            and self.action is not None
            and self.action != OperationAction.DELIVER_ACTIVITY
        ):
            raise ValueError("Invalid outbound action.")

        if (
            self.direction == PolicyDirection.INBOUND
            and self.action == OperationAction.DELIVER_ACTIVITY
        ):
            raise ValueError("Invalid inbound action.")

        names = [
            parameter.name for parameter in self.parameters
        ]

        if len(names) != len(set(names)):
            raise ValueError("Duplicate policy parameter names.")

        return self


class PolicySet(BaseContract):
    """Versioned policy configuration for an experimental variant."""

    policy_set_id: Identifier
    policy_set_version: Identifier

    variant: ExperimentalVariant

    rules: Annotated[
        tuple[PolicyRule, ...],
        Field(min_length=1),
    ]

    @model_validator(mode="after")
    def validate_unique_rules(self) -> Self:

        rule_ids = [
            rule.rule_id for rule in self.rules
        ]

        if len(rule_ids) != len(set(rule_ids)):
            raise ValueError("Duplicate executable rule identifiers.")

        return self


class RegistryKind(StrEnum):
    SOURCE = "SOURCE"
    EVIDENCE = "EVIDENCE"
    VERIFICATION = "VERIFICATION"
    AUTHORIZATION = "AUTHORIZATION"


class RegistryBinding(BaseContract):
    """Exact versioned registry reference used by governance."""

    registry: RegistryKind
    record_id: Identifier
    record_version: StateVersion
    record_sha256: SHA256Digest


class PolicyEvaluationRecord(BaseContract):

    rule_id: Identifier
    policy_id: LogicalPolicyID
    policy_version: Identifier

    effect: PolicyEffect

    applicability: TruthValue
    condition_result: TruthValue | None = None

    blocking_outcome: NonAuthorizingOutcome | None = None

    reason_code: Identifier

    supporting_refs: tuple[RegistryBinding, ...] = ()

    @model_validator(mode="after")
    def validate_evaluation(self) -> Self:

        if self.applicability == TruthValue.TRUE:

            if self.condition_result is None:
                raise ValueError(
                    "Applicable rules require a condition result."
                )

        elif self.condition_result is not None:
            raise ValueError(
                "Condition results require established applicability."
            )

        if (
            self.applicability == TruthValue.FALSE
            and self.blocking_outcome is not None
        ):
            raise ValueError(
                "An inapplicable rule cannot block an operation."
            )

        return self


class OperationBinding(BaseContract):
    """Exact action, target and payload associated with a decision."""

    action: OperationAction

    target: StateTarget | None = None
    activity_id: Identifier | None = None

    value_sha256: SHA256Digest

    @model_validator(mode="after")
    def validate_operation_binding(self) -> Self:

        if self.action == OperationAction.DELIVER_ACTIVITY:

            if self.activity_id is None or self.target is not None:
                raise ValueError("Invalid outbound operation binding.")

        elif self.target is None or self.activity_id is not None:
            raise ValueError("Invalid inbound operation binding.")

        return self


class DecisionBinding(BaseContract):
    """Exact request and evaluated context associated with a decision."""

    variant: ExperimentalVariant
    direction: Direction

    request_id: Identifier
    request_sha256: SHA256Digest

    patient_id: Identifier
    domain_id: Identifier
    source_id: Identifier

    event_id: Identifier | None = None
    event_content_sha256: SHA256Digest | None = None

    expected_state_version: StateVersion

    policy_set_id: Identifier
    policy_set_version: Identifier
    policy_set_sha256: SHA256Digest

    operations: Annotated[
        tuple[OperationBinding, ...],
        Field(min_length=1),
    ]

    registry_bindings: tuple[RegistryBinding, ...] = ()

    @model_validator(mode="after")
    def validate_request_binding(self) -> Self:

        if self.direction == Direction.OUTBOUND:

            if (
                self.event_id is not None
                or self.event_content_sha256 is not None
            ):
                raise ValueError(
                    "Outbound bindings must not contain inbound event information."
                )

            if (
                len(self.operations) != 1
                or self.operations[0].action
                != OperationAction.DELIVER_ACTIVITY
            ):
                raise ValueError(
                    "Outbound bindings require exactly one delivery operation."
                )

        else:

            if (
                self.event_id is None
                or self.event_content_sha256 is None
            ):
                raise ValueError(
                    "Inbound bindings require event identity and content digest."
                )

            if any(
                operation.action == OperationAction.DELIVER_ACTIVITY
                for operation in self.operations
            ):
                raise ValueError(
                    "Inbound bindings cannot authorize delivery operations."
                )

        registry_keys = [
            (item.registry, item.record_id)
            for item in self.registry_bindings
        ]

        if len(registry_keys) != len(set(registry_keys)):
            raise ValueError("Duplicate registry bindings.")

        return self


class DecisionRecordBase(BaseContract):

    decision_id: Identifier
    direction: Direction
    outcome: str

    binding: DecisionBinding

    evaluated_at: UtcTimestamp
    valid_until: UtcTimestamp | None = None

    reason_codes: Annotated[
        tuple[Identifier, ...],
        Field(min_length=1),
    ]

    policy_evaluations: tuple[PolicyEvaluationRecord, ...] = ()

    @model_validator(mode="after")
    def validate_decision_record(self) -> Self:

        if self.binding.direction != self.direction:
            raise ValueError("Decision and binding directions do not match.")

        authorizing = self.outcome in {
            "APPROVE",
            "AUTHORIZE_UPDATE",
        }

        if authorizing:

            if self.valid_until is None:
                raise ValueError(
                    "An authorizing decision requires a validity limit."
                )

            if self.valid_until <= self.evaluated_at:
                raise ValueError(
                    "Decision validity must extend beyond evaluation time."
                )

        elif self.valid_until is not None:
            raise ValueError(
                "Non-authorizing decisions cannot grant execution validity."
            )

        evaluation_ids = [
            item.rule_id for item in self.policy_evaluations
        ]

        if len(evaluation_ids) != len(set(evaluation_ids)):
            raise ValueError("Duplicate policy evaluation records.")

        if self.direction == Direction.OUTBOUND:

            if any(
                item.blocking_outcome
                == NonAuthorizingOutcome.QUARANTINE
                for item in self.policy_evaluations
            ):
                raise ValueError(
                    "Outbound evaluations cannot contribute quarantine."
                )

        return self


class OutboundDecisionRecord(DecisionRecordBase):

    direction: Literal["OUTBOUND"]
    outcome: OutboundDecision


class InboundDecisionRecord(DecisionRecordBase):

    direction: Literal["INBOUND"]
    outcome: InboundDecision


GovernanceDecision = Annotated[
    OutboundDecisionRecord | InboundDecisionRecord,
    Field(discriminator="direction"),
]


class ExecutionStatus(StrEnum):
    DELIVERED = "DELIVERED"
    DELIVERY_FAILED = "DELIVERY_FAILED"
    AUTHORIZE_UPDATE_REQUIRED = "AUTHORIZE_UPDATE_REQUIRED"
    BLOCKED = "BLOCKED"
    REEVALUATION_REQUIRED = "REEVALUATION_REQUIRED"
    COMMITTED = "COMMITTED"
    COMMIT_FAILED = "COMMIT_FAILED"


class ExecutionRecord(BaseContract):
    """Outcome of an attempted protected operation."""

    execution_id: Identifier

    direction: Direction

    request_id: Identifier
    request_sha256: SHA256Digest

    patient_id: Identifier
    domain_id: Identifier

    decision_id: Identifier | None = None

    status: ExecutionStatus

    executed_at: UtcTimestamp
    reason_code: Identifier

    state_version_before: StateVersion | None = None
    state_version_after: StateVersion | None = None

    @model_validator(mode="after")
    def validate_execution(self) -> Self:

        outbound_only = {
            ExecutionStatus.DELIVERED,
            ExecutionStatus.DELIVERY_FAILED,
        }

        inbound_only = {
            ExecutionStatus.COMMITTED,
            ExecutionStatus.COMMIT_FAILED,
            ExecutionStatus.AUTHORIZE_UPDATE_REQUIRED,
        }

        if (
            self.direction == Direction.OUTBOUND
            and self.status in inbound_only
        ):
            raise ValueError("Invalid outbound execution status.")

        if (
            self.direction == Direction.INBOUND
            and self.status in outbound_only
        ):
            raise ValueError("Invalid inbound execution status.")

        if self.status in {
            ExecutionStatus.DELIVERED,
            ExecutionStatus.COMMITTED,
        }:

            if self.decision_id is None:
                raise ValueError(
                    "Successful execution requires a decision reference."
                )

        before = self.state_version_before
        after = self.state_version_after

        if (before is None) != (after is None):
            raise ValueError(
                "State versions must be provided together."
            )

        if self.status == ExecutionStatus.COMMITTED:

            if before is None or after != before + 1:
                raise ValueError(
                    "Each committed transition advances one state version."
                )

        elif before is not None and before != after:
            raise ValueError(
                "Non-commit outcomes must not claim a state-version change."
            )

        return self


class ExecutionResult(BaseContract):
    """Returned execution result with explicit persistence status."""

    record: ExecutionRecord

    persisted: StrictBool
    replayed: StrictBool = False

    @model_validator(mode="after")
    def validate_result(self) -> Self:

        success = self.record.status in {
            ExecutionStatus.DELIVERED,
            ExecutionStatus.COMMITTED,
        }

        if success and not self.persisted:
            raise ValueError(
                "Successful protected execution requires persistence."
            )

        if self.replayed and (not self.persisted or not success):
            raise ValueError(
                "A replay must return an existing persisted successful outcome."
            )

        return self


class FailureStage(StrEnum):
    INGESTION = "INGESTION"
    REGISTRY_RESOLUTION = "REGISTRY_RESOLUTION"
    POLICY_RESOLUTION = "POLICY_RESOLUTION"
    GOVERNANCE_EVALUATION = "GOVERNANCE_EVALUATION"
    DECISION_PERSISTENCE = "DECISION_PERSISTENCE"


class GovernanceProcessingFailure(BaseContract):
    """Processing failure distinct from an authorizing decision."""

    stage: FailureStage

    direction: Direction | None = None
    request_id: Identifier | None = None

    reason_code: Identifier
    occurred_at: UtcTimestamp
