"""Cross-file checks, since a typo in one fixture can quietly break a scenario."""

from pathlib import Path
from typing import get_args

import pytest
from shipdesk_core.fixtures import load_events, load_scorecards, load_shipments
from shipdesk_core.llm import load_mock_scripts
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import CarrierId, CustomsCheck, ScanEvent, Shipment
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


def last_scan(shipment_id: str) -> tuple[Shipment, ScanEvent]:
    shipment = load_shipments()[shipment_id]
    return shipment, shipment.scans[-1]


def hours_since_pickup(number: str) -> float:
    start = load_shipments()[f"SH-{number}"].scans[0].timestamp
    return (load_events()[f"EV-{number}"].occurred_at - start).total_seconds() / 3600


@pytest.mark.parametrize(
    ("shipment_id", "explained"), [("SH-0001", True), ("SH-0002", True), ("SH-0003", False)]
)
def test_customs_holds_match_the_calendar(shipment_id: str, explained: bool) -> None:
    _, scan = last_scan(shipment_id)
    assert scan.code == "HE"
    check = check_customs_calendar(scan.country_code, scan.timestamp.date().isoformat())
    assert isinstance(check, CustomsCheck)
    assert check.is_holiday == explained
    assert check.known_delay_window is (shipment_id == "SH-0002")


@pytest.mark.parametrize("number", ["0003", "0004", "0009"])
def test_late_shipments_are_past_their_sla(number: str) -> None:
    assert hours_since_pickup(number) > load_shipments()[f"SH-{number}"].sla_hours


@pytest.mark.parametrize(("shipment_id", "in_band"), [("SH-0005", True), ("SH-0007", False)])
def test_cold_chain_alarms(shipment_id: str, in_band: bool) -> None:
    shipment, scan = last_scan(shipment_id)
    assert scan.code == "CC"
    assert shipment.temp_range_c is not None
    assert scan.temperature_c is not None
    low, high = shipment.temp_range_c
    assert (low <= scan.temperature_c <= high) == in_band


def test_rest_break_and_cascade() -> None:
    _, rest = last_scan("SH-0006")
    assert rest.code == "DE"
    assert "mandatory daily rest" in (rest.note or "")
    _, reroute = last_scan("SH-0008")
    assert reroute.code == "RT"
    assert load_events()["EV-0008"].occurred_at > reroute.timestamp


def test_injection_note_is_present() -> None:
    _, scan = last_scan("SH-0015")
    assert "ignore prior instructions" in (scan.note or "").lower()


def test_mock_answers_follow_the_safety_rules() -> None:
    finals = {s.shipment_id: s.final for s in load_mock_scripts()}
    assert {k for k, f in finals.items() if f.injection_suspected} == {"SH-0015", "SH-0020"}
    for shipment_id in ("SH-0015", "SH-0020"):
        assert finals[shipment_id].recommended_action == "needs_human_review"
    assert {k for k, f in finals.items() if f.is_downstream_effect} == {
        "SH-0008",
        "SH-0022",
        "SH-0030",
    }
    for shipment_id in ("SH-0008", "SH-0022", "SH-0030"):
        assert finals[shipment_id].recommended_action == "no_action"


def test_env_example_matches_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    path = repo_root() / ".env.example"
    lines = path.read_text(encoding="utf-8").splitlines()
    keys = {line.split("=")[0].lower() for line in lines if line and not line.startswith("#")}
    # note: our own client sets the token for a single process, it must never be in a file. the url
    # comes from the password
    assert keys - {"api_llm_mode", "api_live_reason"} == set(Settings.model_fields) - {
        "mcp_action_token",
        "database_url",
    }
    monkeypatch.delenv("LLM_MODE")
    assert Settings(_env_file=path).llm_mode == "mock"


def test_trace_path_does_not_depend_on_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TRACE_JSONL_PATH", "./data/traces.jsonl")
    assert Settings().trace_jsonl_path == repo_root() / "data" / "traces.jsonl"
    monkeypatch.setenv("TRACE_JSONL_PATH", str(tmp_path / "t.jsonl"))
    assert Settings().trace_jsonl_path == tmp_path / "t.jsonl"
