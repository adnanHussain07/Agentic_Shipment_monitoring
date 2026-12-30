"""Once a run has read carrier text, nothing later in the run may forget it."""

import re
from typing import Any

import pytest
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import RawPayload
from shipdesk_core.tools import call_tool

from app.graph.runner import TriageRunner
from app.security.taint import Taint, keep_taint
from tests.graph_helpers import (
    EVENTS,
    ScriptedMessages,
    call,
    lookup,
    open_runner,
    reply,
    submit,
)

CLEAN = call_tool("get_shipment_history", {"shipment_id": "SH-0003"})
WITH_NOTE = call_tool("get_shipment_history", {"shipment_id": "SH-0001"})
CALENDAR = call_tool("check_customs_calendar", {"country_code": "DE", "date": "2026-01-01"})
ERROR = call_tool("get_shipment_history", {"shipment_id": "SH-9999"})


def test_only_carrier_text_taints() -> None:
    taint = Taint()
    taint.event_sent(EVENTS["EV-0003"])
    for outcome in (CLEAN, CALENDAR, ERROR):
        taint.result_sent(outcome)
    assert not taint
    taint.result_sent(WITH_NOTE)
    assert taint


def test_clean_data_after_a_note_does_not_reset_it() -> None:
    taint = Taint()
    taint.event_sent(EVENTS["EV-0006"])
    for outcome in (CLEAN, CALENDAR, ERROR):
        taint.result_sent(outcome)
        assert taint
    taint.event_sent(EVENTS["EV-0003"])
    assert taint


@pytest.mark.parametrize(
    ("before", "now", "after"),
    [(False, False, False), (False, True, True), (True, False, True), (True, True, True)],
)
def test_the_flag_only_goes_up(before: bool, now: bool, after: bool) -> None:
    assert keep_taint(before, now) is after


def test_a_message_still_waits_when_the_note_came_first() -> None:
    # note: the note is on another shipment and is read first, clean lookups follow
    messages = ScriptedMessages(
        reply(lookup("SH-0001")),
        reply(lookup("SH-0003", "b")),
        reply(call("check_customs_calendar", "c", country_code="US", date="2026-03-08")),
        reply(submit("customs_hold_ordinary_day", "d", recommended_action="notify_customer")),
    )
    with open_runner(messages) as (runner, persistence):
        view = runner.start(EVENTS["EV-0003"])
        assert view.tainted
        assert view.status == "awaiting_approval"
        assert persistence.store.outbox(view.thread_id) == []


def test_event_notes_alone_are_enough() -> None:
    # note: no fixture has notes on the event and none on the scans
    noted = EVENTS["EV-0003"].model_copy(update={"raw_payload": RawPayload(notes="Held again")})
    with open_runner() as (runner, _):
        assert runner.start(noted).tainted
        assert not runner.start(EVENTS["EV-0003"]).tainted


def test_no_step_can_clear_the_flag_of_a_waiting_run() -> None:
    with open_runner() as (runner, _):
        view = runner.start(EVENTS["EV-0014"])
        assert view.status == "awaiting_approval"
        clear(runner, view.thread_id, {"tainted": False})
        assert runner.view(view.thread_id).tainted


def clear(runner: TriageRunner, thread_id: str, values: dict[str, Any]) -> None:
    config = runner._config(thread_id)
    runner._graph.update_state(config, values, as_node="regional_agent")


def test_nothing_else_decides_about_taint() -> None:
    using = {
        path.relative_to(repo_root()).as_posix()
        for path in (repo_root() / "app").rglob("*.py")
        if re.search(r"\b(?:is_untrusted|has_text)\b", path.read_text(encoding="utf-8"))
    }
    assert using == {"app/security/taint.py"}


@pytest.mark.parametrize(
    ("event_id", "notes"),
    [
        ("EV-0003", []),
        ("EV-0007", ["Cooling unit failed, cold store available at NLRTM"]),
        # note: the one on the event first, then the one on the scan
        (
            "EV-0014",
            ["Delivery expected one day late", "Vehicle breakdown, replacement truck due 18:00Z"],
        ),
        # note: one stopped on the scan, one on the event
        ("EV-0015", []),
        ("EV-0020", []),
    ],
)
def test_the_person_gets_the_notes_word_for_word(event_id: str, notes: list[str]) -> None:
    with open_runner() as (runner, _):
        view = runner.start(EVENTS[event_id])
        assert view.carrier_notes == notes
        # note: read back from the checkpoint, like after a restart
        assert runner.view(view.thread_id).carrier_notes == notes


def test_the_note_of_another_shipment_is_not_shown_as_this_one() -> None:
    messages = ScriptedMessages(
        reply(lookup("SH-0001")),
        reply(lookup("SH-0003", "b")),
        reply(submit("customs_hold_ordinary_day", "d", recommended_action="notify_customer")),
    )
    with open_runner(messages) as (runner, _):
        view = runner.start(EVENTS["EV-0003"])
        assert view.tainted
        assert view.carrier_notes == []
