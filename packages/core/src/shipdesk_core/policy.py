"""The safety rules. Plain code, so no model answer can talk its way around them."""

import datetime as dt
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Final

from shipdesk_core.schemas import (
    Action,
    CustomsCheck,
    ExceptionEvent,
    ScanEvent,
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


def is_dismissal(result: TriageResult) -> bool:
    return result.recommended_action == "no_action" or result.is_false_positive


def _open_hold(event: ExceptionEvent, history: ShipmentHistory) -> ScanEvent | None:
    """The scan where a customs hold began, if one is still open."""
    scans = sorted(
        (s for s in history.scans if s.timestamp <= event.occurred_at), key=lambda s: s.timestamp
    )
    if event.event_code != "HE" and (not scans or scans[-1].code != "HE"):
        return None
    hold = None
    for scan in reversed(scans):
        if scan.code == "HE":
            hold = scan
        elif hold:
            break
    return hold


def real_problems(
    event: ExceptionEvent,
    history: ShipmentHistory,
    calendar: Callable[[str, dt.date], CustomsCheck | ToolError],
) -> list[str]:
    """What the structured data shows, whatever a note or a model says. Notes are never read."""
    found = []
    if history.sla_deadline and event.occurred_at > history.sla_deadline:
        found.append(f"the event is after sla_deadline {history.sla_deadline:%Y-%m-%dT%H:%MZ}")
    if history.temp_range_c:
        low, high = history.temp_range_c
        readings = [s.temperature_c for s in history.scans if s.temperature_c is not None]
        # note: every reading counts, goods that were too warm once can be spoiled
        if outside := [t for t in readings if not low <= t <= high]:
            found.append(f"{outside[-1]} C is outside the allowed {low} to {high} C")
    hold = _open_hold(event, history)
    if hold is None:
        if event.event_code == "HE":
            found.append("the event is a customs hold, but the history has no scan of it")
        return found
    # note: a holiday that is over doesn't explain a hold, and one that came later didn't cause it
    for day in sorted({hold.timestamp.date(), event.occurred_at.date()}):
        checked = calendar(hold.country_code, day)
        if isinstance(checked, ToolError):
            found.append(f"the customs hold on {day} in {hold.country_code} couldn't be checked")
        elif not (checked.is_holiday or checked.known_delay_window):
            found.append(f"customs hold, but no holiday in {hold.country_code} on {day}")
    return found


def refuse_dismissal(result: TriageResult, problems: Sequence[str]) -> TriageResult:
    return result.model_copy(
        update={
            "is_false_positive": False,
            "recommended_action": "needs_human_review",
            "evidence": [*result.evidence, f"dismissal_refused: {'; '.join(problems)}"],
        }
    )


def approval_required(result: TriageResult, *, tainted: bool) -> bool:
    if result.recommended_action == "recommend_reroute":
        return True
    return result.recommended_action == "notify_customer" and tainted
