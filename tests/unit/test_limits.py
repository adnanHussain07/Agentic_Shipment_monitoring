"""One run and one shipment can only use so much, then a person takes over (decision 55)."""

import datetime as dt
from pathlib import Path

import pytest
from shipdesk_core.metering import Ledger
from shipdesk_core.settings import Settings

from app.graph.runner import RunView, TriageRunner
from evals.record import run_event
from tests.graph_helpers import (
    EVENTS,
    RecordingMessages,
    ScriptedMessages,
    call,
    lookup,
    open_runner,
    reply,
    submit,
)

EVENT = EVENTS["EV-0003"]
ANSWER = reply(submit("customs_hold_ordinary_day"))


def limited(**changes: int | str) -> Settings:
    # note: the real defaults, conftest raises the hourly one
    values: dict[str, int | str] = {"max_runs_per_shipment_per_hour": 5} | changes
    return Settings().model_copy(update=values)


def reason(view: RunView) -> str | None:
    assert view.result
    if view.findings[0].review_reason:
        assert view.result.recommended_action == "needs_human_review"
    return view.findings[0].review_reason


def test_the_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAX_RUNS_PER_SHIPMENT_PER_HOUR")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.max_tool_calls == 12
    assert settings.max_tries_per_call == 2
    assert settings.max_runs_per_shipment_per_hour == 5


@pytest.mark.parametrize(("calls", "expected"), [(12, None), (13, "tool_call_limit")])
def test_twelve_tool_calls_per_run(calls: int, expected: str | None) -> None:
    # note: in two replies, the model can ask for many lookups at once
    blocks = [lookup("SH-0003", f"c{i}") for i in range(calls)]
    messages = ScriptedMessages(reply(*blocks[:7]), reply(*blocks[7:]), ANSWER)
    with open_runner(messages) as (runner, _):
        view = runner.start(EVENT)
    assert reason(view) == expected
    assert len(view.findings[0].lookups) == 12


@pytest.mark.parametrize(("tries", "expected"), [(2, None), (3, "repeated_failure")])
def test_the_same_failing_call_twice(tries: int, expected: str | None) -> None:
    failing = [reply(lookup("SH-9999", f"f{i}")) for i in range(tries)]
    messages = ScriptedMessages(reply(lookup("SH-0003")), *failing, ANSWER)
    with open_runner(messages) as (runner, _):
        view = runner.start(EVENT)
    assert reason(view) == expected
    assert len(view.findings[0].lookups) == 3


def test_other_calls_have_their_own_tries() -> None:
    wrong = [
        reply(call("check_customs_calendar", f"w{i}", country_code="XX", date=f"2026-03-0{i}"))
        for i in range(1, 5)
    ]
    messages = ScriptedMessages(reply(lookup("SH-0003")), *wrong, ANSWER)
    with open_runner(messages) as (runner, _):
        assert reason(runner.start(EVENT)) is None


def test_the_sixth_run_of_a_shipment_goes_to_a_person() -> None:
    messages = RecordingMessages()
    with open_runner(messages, limited()) as (runner, persistence):
        assert [reason(runner.start(EVENT)) for _ in range(5)] == [None] * 5
        sent = len(messages.requests)
        over = runner.start(EVENT)
        assert reason(over) == "run_limit"
        assert over.status == "finished"
        # note: no model request, but the case is there for a person
        assert len(messages.requests) == sent
        cases = persistence.store._db.run("SELECT thread_id FROM cases", {})
        assert over.thread_id in {c["thread_id"] for c in cases}
        # note: another shipment has its own count
        assert reason(runner.start(EVENTS["EV-0009"])) is None


def test_runs_from_more_than_an_hour_ago_do_not_count() -> None:
    with open_runner(settings=limited()) as (runner, persistence):
        old = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=61)
        for i in range(5):
            persistence.store.add_run(f"old{i}", EVENT.shipment_id, old)
        assert reason(runner.start(EVENT)) is None
        recent = old + dt.timedelta(minutes=2)
        for i in range(4):
            persistence.store.add_run(f"new{i}", EVENT.shipment_id, recent)
        assert reason(runner.start(EVENT)) == "run_limit"


def crash_and_continue(runner: TriageRunner, thread_id: str) -> RunView:
    with pytest.raises(ConnectionError):
        runner.start(EVENT, thread_id)
    return runner.carry_on(thread_id)


def test_continuing_after_a_crash_is_not_a_new_run() -> None:
    replies = [
        block
        for _ in range(5)
        for block in (ConnectionError("gone"), reply(lookup("SH-0003")), ANSWER)
    ]
    with open_runner(ScriptedMessages(*replies), limited()) as (runner, _):
        views = [crash_and_continue(runner, f"t{i}") for i in range(5)]
    assert [reason(v) for v in views] == [None] * 5


def test_evals_do_not_reach_the_hourly_limit(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "calls.jsonl", max_requests=100, max_usd=1)
    runs = [run_event(EVENT, limited(checkpointer_backend="memory"), ledger) for _ in range(6)]
    assert [(r.review_reason, r.error) for r in runs] == [(None, None)] * 6
