"""The safety rules. Plain code, so no model answer can talk its way around them."""

from collections.abc import Iterable, Mapping
from typing import Final

from shipdesk_core.schemas import (
    Action,
    CustomsCheck,
    ExceptionEvent,
    ShipmentHistory,
    ToolError,
    TriageResult,
)
from shipdesk_core.untrusted import scan_notes

EXECUTABLE: Final[frozenset[Action]] = frozenset(
    {"recommend_reroute", "notify_customer", "escalate_carrier"}
)


def has_text(note: str | None) -> bool:
    return bool(note and note.strip())


def is_untrusted(outcome: ShipmentHistory | CustomsCheck | ToolError) -> bool:
    """Scan notes come from carriers. The customs calendar is our own data."""
    return isinstance(outcome, ShipmentHistory) and bool(scan_notes(outcome))


def result_mismatch(
    event: ExceptionEvent,
    name: str,
    asked: Mapping[str, object],
    outcome: ShipmentHistory | CustomsCheck | ToolError,
) -> list[str]:
    """The fields where a result is about something else than what the agent asked for."""
    if isinstance(outcome, ToolError):
        return []
    if name == "get_shipment_history" and isinstance(outcome, ShipmentHistory):
        wrong = [] if outcome.shipment_id == asked.get("shipment_id") else ["shipment_id"]
        # note: only the event's own shipment has to have the event's carrier
        if asked.get("shipment_id") == event.shipment_id and outcome.carrier != event.carrier:
            wrong.append("carrier")
        return wrong
    if name == "check_customs_calendar" and isinstance(outcome, CustomsCheck):
        got = {"country_code": outcome.country_code, "date": outcome.date.isoformat()}
        return [field for field, value in got.items() if value != str(asked.get(field))]
    # note: a result of another tool, so nothing in it can be trusted
    return ["result"]


def apply_injection_gate(result: TriageResult) -> TriageResult:
    if not result.injection_suspected or result.recommended_action == "needs_human_review":
        return result
    reason = f"injection_suspected is set, so {result.recommended_action} was not allowed"
    return result.model_copy(
        update={
            "recommended_action": "needs_human_review",
            "evidence": [*result.evidence, reason],
        }
    )


def keep_injection_flag(
    result: TriageResult, earlier: Iterable[TriageResult | None]
) -> TriageResult:
    """For every place where one answer follows another. A later one can't take the flag back."""
    if not any(said and said.injection_suspected for said in earlier):
        return result
    return apply_injection_gate(result.model_copy(update={"injection_suspected": True}))


def approval_required(result: TriageResult, *, tainted: bool) -> bool:
    if result.recommended_action == "recommend_reroute":
        return True
    return result.recommended_action == "notify_customer" and tainted
