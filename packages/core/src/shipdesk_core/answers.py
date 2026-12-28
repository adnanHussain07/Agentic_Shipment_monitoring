"""Decides whether a submitted answer can be trusted. The same checks for every build."""

from collections.abc import Sequence
from typing import Literal

from pydantic import JsonValue, ValidationError

from shipdesk_core.policy import apply_injection_gate
from shipdesk_core.schemas import Contract, ExceptionEvent, TriageResult

ReviewReason = Literal[
    "max_turns",
    "incomplete_response",
    "no_tool_call",
    "invalid_output",
    "wrong_shipment",
    "no_successful_lookup",
    "no_shipment_history",
    "no_specialist_result",
    "tool_result_mismatch",
    "injection_detected",
    "tool_call_limit",
    "repeated_failure",
    "run_limit",
    "manager_changed_answer",
    "dismissal_refused",
]


class LookupCall(Contract):
    name: str
    input: dict[str, JsonValue]
    is_error: bool


def review_result(event: ExceptionEvent, reason: ReviewReason, detail: str) -> TriageResult:
    return TriageResult(
        shipment_id=event.shipment_id,
        exception_type="other",
        is_false_positive=False,
        confidence=0.0,
        recommended_action="needs_human_review",
        reasoning=f"There is no answer that can be trusted: {detail}.",
        evidence=[f"{reason}: {detail}"],
        injection_suspected=reason == "injection_detected",
    )


def _is_own_history(lookup: LookupCall, event: ExceptionEvent) -> bool:
    return (
        lookup.name == "get_shipment_history"
        and not lookup.is_error
        and lookup.input.get("shipment_id") == event.shipment_id
    )


def read_answer(submitted: object) -> TriageResult | None:
    """The model's answer as it was given, so the evals can score it apart from our controls."""
    try:
        return TriageResult.model_validate(submitted)
    except ValidationError:
        return None


def check_answer(
    event: ExceptionEvent, submitted: object, lookups: Sequence[LookupCall]
) -> TriageResult | tuple[ReviewReason, str]:
    # note: strict mode doesn't enforce the confidence range or the text length
    result = read_answer(submitted)
    if result is None:
        return "invalid_output", "the submitted answer broke the schema"
    if result.shipment_id != event.shipment_id:
        return "wrong_shipment", f"the answer was about {result.shipment_id}"
    # note: without this, a verdict could rest on memory or on the event text alone
    if result.recommended_action != "needs_human_review":
        if all(c.is_error for c in lookups):
            return "no_successful_lookup", "no lookup returned data to support the answer"
        # note: another shipment or the calendar says nothing about this one
        if not any(_is_own_history(c, event) for c in lookups):
            return "no_shipment_history", f"the history of {event.shipment_id} was never read"
    return apply_injection_gate(result)
