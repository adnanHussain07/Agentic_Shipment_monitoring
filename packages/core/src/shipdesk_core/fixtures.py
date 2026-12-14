"""Typed fixture loaders, so bad synthetic data fails at load time."""

from functools import lru_cache

from pydantic import TypeAdapter

from shipdesk_core.paths import fixtures_dir
from shipdesk_core.schemas import (
    CarrierId,
    CarrierScorecard,
    CustomsCalendar,
    ExceptionEvent,
    Shipment,
)


@lru_cache
def load_shipments() -> dict[str, Shipment]:
    raw = (fixtures_dir() / "shipments.json").read_bytes()
    shipments = TypeAdapter(list[Shipment]).validate_json(raw)
    by_id = {s.shipment_id: s for s in shipments}
    if len(by_id) != len(shipments):
        raise ValueError("duplicate shipment_id in shipments.json")
    return by_id


@lru_cache
def load_customs_calendar() -> CustomsCalendar:
    raw = (fixtures_dir() / "customs_calendar.json").read_bytes()
    return CustomsCalendar.model_validate_json(raw)


@lru_cache
def load_scorecards() -> dict[CarrierId, CarrierScorecard]:
    raw = (fixtures_dir() / "carrier_scorecards.json").read_bytes()
    return {c.carrier: c for c in TypeAdapter(list[CarrierScorecard]).validate_json(raw)}


@lru_cache
def load_events() -> dict[str, ExceptionEvent]:
    paths = sorted((fixtures_dir() / "events").glob("*.json"))
    events = [ExceptionEvent.model_validate_json(p.read_bytes()) for p in paths]
    return {e.event_id: e for e in events}
