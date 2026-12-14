"""Cross-file checks, since a typo in one fixture can quietly break a scenario."""

from typing import get_args

import pytest
from shipdesk_core.fixtures import load_events, load_scorecards, load_shipments
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import CarrierId, CustomsCheck
from shipdesk_core.settings import Settings
from shipdesk_core.tools import check_customs_calendar


def test_enough_shipments_for_every_carrier() -> None:
    shipments = load_shipments()
    assert len(shipments) >= 15
    assert {s.carrier for s in shipments.values()} == set(get_args(CarrierId))
    assert load_scorecards().keys() == set(get_args(CarrierId))


def test_scans_are_in_order_and_cold_chain_has_readings() -> None:
    for shipment in load_shipments().values():
        times = [scan.timestamp for scan in shipment.scans]
        assert times == sorted(times), shipment.shipment_id
        for scan in shipment.scans:
            assert (scan.temperature_c is not None) == shipment.cold_chain, shipment.shipment_id


def test_every_shipment_has_a_matching_event() -> None:
    shipments = load_shipments()
    events = load_events().values()
    assert {e.shipment_id for e in events} - shipments.keys() == {"SH-9999"}
    assert shipments.keys() <= {e.shipment_id for e in events}
    for event in events:
        shipment = shipments.get(event.shipment_id)
        if shipment:
            assert event.carrier == shipment.carrier
            assert event.occurred_at >= shipment.scans[-1].timestamp


def test_calendar_covers_every_country_we_ship_through() -> None:
    for shipment in load_shipments().values():
        for country in {scan.country_code for scan in shipment.scans}:
            assert isinstance(check_customs_calendar(country, "2026-02-01"), CustomsCheck)


def test_env_example_is_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LLM_MODE")
    settings = Settings(_env_file=repo_root() / ".env.example")
    assert settings.llm_mode == "mock"
    assert settings.capture_tool_io == "redacted"
