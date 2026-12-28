import datetime as dt
import json
from pathlib import Path

import pytest
from shipdesk_core.fixtures import load_events, load_shipments
from shipdesk_core.schemas import (
    CarrierScorecard,
    CustomsCheck,
    NotificationReceipt,
    ShipmentHistory,
    ToolError,
)
from shipdesk_core.tools import (
    DISPATCH,
    TOOLS,
    OutboxRecord,
    call_tool,
    check_customs_calendar,
    get_carrier_scorecard,
    get_shipment_history,
    notify_customer,
)


def test_history_found() -> None:
    shipment = get_shipment_history("SH-0001")
    assert isinstance(shipment, ShipmentHistory)
    assert shipment.carrier == "dhl"
    assert shipment.scans[-1].code == "HE"


@pytest.mark.parametrize("shipment_id", sorted(load_shipments()))
def test_the_model_never_sees_the_customer_reference(shipment_id: str) -> None:
    outcome = call_tool("get_shipment_history", {"shipment_id": shipment_id})
    assert load_shipments()[shipment_id].customer_ref not in outcome.model_dump_json()
    assert "customer_ref" not in outcome.model_dump_json()


def test_the_deadline_counts_from_the_pickup() -> None:
    outcome = call_tool("get_shipment_history", {"shipment_id": "SH-0003"})
    # note: read the json, that is what the model gets
    deadline = json.loads(outcome.model_dump_json())["sla_deadline"]
    assert deadline == "2026-03-11T04:00:00Z"
    late = load_events()["EV-0003"].occurred_at - dt.datetime.fromisoformat(deadline)
    assert late == dt.timedelta(hours=11)


def test_no_pickup_scan_means_no_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    shipment = load_shipments()["SH-0003"]
    scans = [s for s in shipment.scans if s.code != "PU"]
    assert scans
    changed = shipment.model_copy(update={"scans": scans})
    monkeypatch.setattr("shipdesk_core.tools.load_shipments", lambda: {"SH-0003": changed})
    outcome = call_tool("get_shipment_history", {"shipment_id": "SH-0003"})
    assert json.loads(outcome.model_dump_json())["sla_deadline"] is None


def test_history_is_a_copy() -> None:
    first = get_shipment_history("SH-0001")
    assert isinstance(first, ShipmentHistory)
    first.scans.clear()
    second = get_shipment_history("SH-0001")
    assert isinstance(second, ShipmentHistory)
    assert second.scans


def test_history_not_found() -> None:
    error = get_shipment_history("SH-9999")
    assert isinstance(error, ToolError)
    assert error.error == "shipment_not_found"
    assert error.retryable is False


@pytest.mark.parametrize("shipment_id", ["not-an-id", "SH-\u0966\u0966\u0966\u0967"])
def test_history_bad_id(shipment_id: str) -> None:
    error = get_shipment_history(shipment_id)
    assert isinstance(error, ToolError)
    assert error.error == "invalid_argument"


@pytest.mark.parametrize(
    ("country", "date", "holiday", "delay"),
    [
        ("DE", "2026-01-01", True, False),
        ("CN", "2026-02-17", True, True),
        ("CN", "2026-02-10", False, True),
        ("CN", "2026-03-03", False, True),
        ("CN", "2026-03-04", False, False),
        ("US", "2026-03-11", False, False),
    ],
)
def test_calendar(country: str, date: str, holiday: bool, delay: bool) -> None:
    check = check_customs_calendar(country, date)
    assert isinstance(check, CustomsCheck)
    assert (check.is_holiday, check.known_delay_window) == (holiday, delay)
    assert check.note


@pytest.mark.parametrize(
    ("date", "weekend"), [("2026-03-07", True), ("2026-03-08", True), ("2026-03-09", False)]
)
def test_calendar_points_out_weekends(date: str, weekend: bool) -> None:
    check = check_customs_calendar("US", date)
    assert isinstance(check, CustomsCheck)
    assert ("reduced hours" in check.note) == weekend
    assert check.is_holiday is False


@pytest.mark.parametrize(
    ("country", "date"),
    [
        ("FR", "2026-01-01"),
        ("DE", "2026-12-25"),
        ("DE", "yesterday"),
        ("Germany", "2026-01-01"),
        ("DE", "1767225600"),
        ("DE", "2026-01-01T00:00:00"),
    ],
)
def test_calendar_says_when_it_does_not_know(country: str, date: str) -> None:
    error = check_customs_calendar(country, date)
    assert isinstance(error, ToolError)
    assert error.error == "invalid_argument"


def test_scorecard() -> None:
    card = get_carrier_scorecard("maersk")
    assert isinstance(card, CarrierScorecard)
    assert card.carrier == "maersk"
    assert isinstance(get_carrier_scorecard("acme"), ToolError)


def test_notify_customer_appends_to_outbox(tmp_path: Path) -> None:
    outbox = tmp_path / "data" / "outbox.jsonl"
    for text in ("Delayed by a day", "Verzögert"):
        assert isinstance(notify_customer("SH-0009", text, outbox=outbox), NotificationReceipt)
    lines = outbox.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["message"] for line in lines] == ["Delayed by a day", "Verzögert"]


def test_notify_customer_can_write_somewhere_else(tmp_path: Path) -> None:
    records: list[OutboxRecord] = []
    outbox = tmp_path / "outbox.jsonl"
    receipt = notify_customer("SH-0009", "Delayed", outbox=outbox, write=records.append)
    assert isinstance(receipt, NotificationReceipt)
    assert [r.message for r in records] == ["Delayed"]
    assert not outbox.exists()


def test_outbox_defaults_to_the_data_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shipdesk_core.tools.repo_root", lambda: tmp_path)
    notify_customer("SH-0009", "hi")
    assert (tmp_path / "data" / "outbox.jsonl").is_file()


@pytest.mark.parametrize(("shipment_id", "text"), [("SH-9999", "hi"), ("SH-0009", "  ")])
def test_notify_customer_rejects_bad_input(shipment_id: str, text: str, tmp_path: Path) -> None:
    outbox = tmp_path / "outbox.jsonl"
    assert isinstance(notify_customer(shipment_id, text, outbox=outbox), ToolError)
    assert not outbox.exists()


def test_model_only_gets_read_only_tools() -> None:
    names = {tool["name"] for tool in TOOLS}
    assert names == set(DISPATCH) == {"get_shipment_history", "check_customs_calendar"}


def test_call_tool_runs_a_valid_call() -> None:
    args = {"country_code": "DE", "date": "2026-01-01"}
    assert call_tool("check_customs_calendar", args) == check_customs_calendar(**args)


@pytest.mark.parametrize(
    ("name", "tool_input"),
    [
        ("get_shipment_history", {}),
        ("get_shipment_history", {"shipment_id": "SH-0001", "extra": 1}),
        ("get_shipment_history", "SH-0001"),
        ("check_customs_calendar", {"country_code": "DE"}),
        ("notify_customer", {"shipment_id": "SH-0001", "message": "hi"}),
    ],
)
def test_call_tool_turns_bad_calls_into_errors(name: str, tool_input: object) -> None:
    error = call_tool(name, tool_input)
    assert isinstance(error, ToolError)
    assert error.error == "invalid_argument"
