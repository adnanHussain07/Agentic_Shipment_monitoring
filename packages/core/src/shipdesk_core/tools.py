"""The one implementation of every domain tool; builds only wrap these."""

import datetime as dt
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Final, get_args

from pydantic import BaseModel, ValidationError

from shipdesk_core.fixtures import load_customs_calendar, load_scorecards, load_shipments
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import (
    CarrierId,
    CarrierScorecard,
    CheckCustomsCalendarInput,
    CustomsCheck,
    GetShipmentHistoryInput,
    NotificationReceipt,
    Shipment,
    ShipmentHistory,
    ToolError,
)

if TYPE_CHECKING:
    # note: a type only. importing it for real would make every MCP server start slowly
    from anthropic.types import ToolParam

ToolOutcome = ShipmentHistory | CustomsCheck | ToolError


class OutboxRecord(NotificationReceipt):
    message: str


def invalid_argument(message: str) -> ToolError:
    return ToolError(error="invalid_argument", message=message, retryable=False)


def bad_input(exc: ValidationError) -> ToolError:
    problems = (f"{'.'.join(map(str, e['loc'])) or 'input'}: {e['msg']}" for e in exc.errors())
    return invalid_argument("; ".join(problems))


def _find_shipment(shipment_id: str) -> Shipment | ToolError:
    try:
        args = GetShipmentHistoryInput(shipment_id=shipment_id)
    except ValidationError as exc:
        return bad_input(exc)
    shipment = load_shipments().get(args.shipment_id)
    if shipment is None:
        return ToolError(
            error="shipment_not_found",
            message=f"No shipment with ID {shipment_id}. Check the ID or ask for human review.",
            retryable=False,
        )
    return shipment


def get_shipment_history(shipment_id: str) -> ShipmentHistory | ToolError:
    found = _find_shipment(shipment_id)
    if isinstance(found, ToolError):
        return found
    # note: a new object without customer_ref, so the model can't repeat it and the cache stays safe
    # note: sla_deadline is calculated again, it is not an input
    data = found.model_dump(exclude={"customer_ref", "sla_deadline"})
    return ShipmentHistory.model_validate(data)


def check_customs_calendar(country_code: str, date: str) -> CustomsCheck | ToolError:
    try:
        args = CheckCustomsCalendarInput.model_validate(
            {"country_code": country_code, "date": date}
        )
    except ValidationError as exc:
        return bad_input(exc)
    calendar = load_customs_calendar()
    entries = calendar.countries.get(args.country_code)
    # note: "no data" is not the same as "no holiday", so say it instead of returning false
    if entries is None:
        return invalid_argument(f"No customs calendar for country {args.country_code}.")
    if not calendar.coverage_start <= args.date <= calendar.coverage_end:
        return invalid_argument(
            f"The calendar only covers {calendar.coverage_start} to {calendar.coverage_end}."
        )
    hits = [e for e in entries if e.start <= args.date <= e.end]
    notes = [e.note for e in hits] or ["No holiday or delay window listed."]
    if args.date.weekday() >= 5:
        notes.append(f"{args.date:%A}: customs may be closed or run reduced hours.")
    return CustomsCheck(
        country_code=args.country_code,
        date=args.date,
        is_holiday=any(e.kind == "holiday" for e in hits),
        known_delay_window=any(e.kind == "delay_window" for e in hits),
        note=" ".join(n if n.endswith(".") else f"{n}." for n in notes),
    )


def get_carrier_scorecard(carrier: str) -> CarrierScorecard | ToolError:
    for known in get_args(CarrierId):
        if carrier == known:
            return load_scorecards()[known].model_copy(deep=True)
    known_carriers = ", ".join(get_args(CarrierId))
    return invalid_argument(f"Unknown carrier {carrier!r}. Use one of: {known_carriers}.")


def notify_customer(
    shipment_id: str,
    message: str,
    *,
    outbox: Path | None = None,
    write: Callable[[OutboxRecord], None] | None = None,
) -> NotificationReceipt | ToolError:
    """Only queues to an outbox, because nothing here may reach a real customer."""
    found = _find_shipment(shipment_id)
    if isinstance(found, ToolError):
        return found
    if not message.strip():
        return invalid_argument("message must not be empty.")
    receipt = NotificationReceipt(shipment_id=shipment_id, queued_at=dt.datetime.now(dt.UTC))
    record = OutboxRecord(**receipt.model_dump(), message=message)
    if write:
        write(record)
        return receipt
    path = outbox or repo_root() / "data" / "outbox.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(record.model_dump_json() + "\n")
    return receipt


TOOLS: "Final[list[ToolParam]]" = [
    {
        "name": "get_shipment_history",
        "description": "Fetch scan history and metadata for a shipment by ID.",
        "input_schema": GetShipmentHistoryInput.model_json_schema(),
    },
    {
        "name": "check_customs_calendar",
        "description": (
            "Check whether a given country/date falls on a customs holiday or known "
            "processing delay window."
        ),
        "input_schema": CheckCustomsCalendarInput.model_json_schema(),
    },
]

# note: read-only tools only. notify_customer stays out so the model can never reach it
DISPATCH: Final[Mapping[str, Callable[..., ToolOutcome]]] = {
    "get_shipment_history": get_shipment_history,
    "check_customs_calendar": check_customs_calendar,
}

_INPUTS: Final[Mapping[str, type[BaseModel]]] = {
    "get_shipment_history": GetShipmentHistoryInput,
    "check_customs_calendar": CheckCustomsCalendarInput,
}


def call_tool(name: str, tool_input: object) -> ToolOutcome:
    """Run a model's tool call; a malformed one comes back as an error it can fix."""
    if name not in DISPATCH:
        return invalid_argument(f"Unknown tool {name!r}. Use one of: {', '.join(DISPATCH)}.")
    try:
        args = _INPUTS[name].model_validate(tool_input)
    except ValidationError as exc:
        return bad_input(exc)
    return DISPATCH[name](**args.model_dump(mode="json"))
