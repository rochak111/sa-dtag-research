"""Exact request and operation binding construction."""

from sa_dtag.schemas.authority import (
    OperationAction,
    transition_value_digest,
)

from sa_dtag.schemas.common import Direction

from sa_dtag.schemas.governance import OperationBinding

from sa_dtag.schemas.requests import (
    FeedbackEvent,
    RecommendationCandidate,
    StateTransition,
    contract_digest,
    feedback_content_digest,
)


class RequestBindingError(ValueError):
    """A request cannot be bound to its required context."""


def build_request_binding_fields(
    request: RecommendationCandidate | StateTransition,
    event: FeedbackEvent | None = None,
) -> dict:
    """
    Construct canonical request-specific decision binding fields.

    Policy and registry references must be supplied separately
    by the governance evaluation process.
    """

    if isinstance(request, RecommendationCandidate):

        if event is not None:
            raise RequestBindingError(
                "Outbound requests cannot bind feedback events"
            )

        return {
            "direction": Direction.OUTBOUND,
            "request_id": request.candidate_id,
            "request_sha256": contract_digest(request),
            "patient_id": request.patient_id,
            "domain_id": request.domain_id,
            "source_id": request.source_id,
            "event_id": None,
            "event_content_sha256": None,
            "expected_state_version": (
                request.expected_state_version
            ),
            "operations": (
                OperationBinding(
                    action=OperationAction.DELIVER_ACTIVITY,
                    activity_id=request.activity.activity_id,
                    value_sha256=contract_digest(
                        request.activity
                    ),
                ),
            ),
        }

    if isinstance(request, StateTransition):

        if not isinstance(event, FeedbackEvent):
            raise RequestBindingError(
                "Inbound requests require a feedback event"
            )

        if (
            request.event_id != event.event_id
            or request.source_id != event.source_id
        ):
            raise RequestBindingError(
                "Feedback event identity does not match transition"
            )

        operations = tuple(
            OperationBinding(
                action=OperationAction(
                    operation.action.value
                ),
                target=operation.target,
                value_sha256=transition_value_digest(
                    operation.value
                ),
            )
            for operation in request.operations
        )

        return {
            "direction": Direction.INBOUND,
            "request_id": request.transition_id,
            "request_sha256": contract_digest(request),
            "patient_id": request.patient_id,
            "domain_id": request.domain_id,
            "source_id": request.source_id,
            "event_id": event.event_id,
            "event_content_sha256": (
                feedback_content_digest(event)
            ),
            "expected_state_version": (
                request.expected_state_version
            ),
            "operations": operations,
        }

    raise TypeError(
        f"Unsupported request type: "
        f"{type(request).__name__}"
    )
