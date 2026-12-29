"""Caching, routing and lookups side by side. None of them may change an answer."""

import threading
from typing import Any

import httpx2
import pytest
from anthropic import APIConnectionError, APIStatusError
from shipdesk_core.settings import Settings
from shipdesk_core.specialists import SPECIALISTS

from app.caching import prewarm, system_of
from app.concurrency import run_parallel, without_repeats
from app.graph.runner import RunView
from app.routing import first_route
from tests.graph_helpers import (
    EVENTS,
    SCRIPTS,
    RecordingMessages,
    ScriptedMessages,
    client_with,
    lookup,
    open_runner,
    reply,
    submit,
)

TWO = {"model_fast": "small", "model_strong": "large"}
REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def status(code: int) -> APIStatusError:
    return APIStatusError("x", response=httpx2.Response(code, request=REQUEST), body=None)


def start(messages: Any, event_id: str, **settings: Any) -> RunView:
    with open_runner(messages, Settings(**(TWO | settings))) as (runner, _):
        return runner.start(EVENTS[event_id])


def models(messages: Any) -> list[str]:
    return [r["model"] for r in messages.requests]


def test_tools_and_system_prompt_are_marked_for_the_cache() -> None:
    messages = RecordingMessages()
    start(messages, "EV-0003")
    [block] = messages.requests[0]["system"]
    assert block["text"] == SPECIALISTS["dhl"].system
    assert block["cache_control"] == {"type": "ephemeral"}


def test_the_cache_can_be_switched_off() -> None:
    settings = Settings(prompt_cache=False)
    assert system_of(SPECIALISTS["dhl"], settings) == SPECIALISTS["dhl"].system
    messages = RecordingMessages()
    assert prewarm(client_with(messages), settings) == []
    assert messages.requests == []


def test_the_warm_up_sends_exactly_what_real_requests_start_with() -> None:
    warm, real = RecordingMessages(), RecordingMessages()
    prewarm(client_with(warm), Settings(**TWO))  # type: ignore[arg-type]
    assert [r["max_tokens"] for r in warm.requests] == [0] * 6
    prefixes = [(r["model"], r["system"], r["tools"], r["tool_choice"]) for r in warm.requests]
    for event_id in ("EV-0001", "EV-0009", "EV-0011", "EV-0007", "EV-0025", "EV-0031"):
        start(real, event_id)
    for r in real.requests:
        assert (r["model"], r["system"], r["tools"], r["tool_choice"]) in prefixes


def test_a_failed_warm_up_stops_nothing() -> None:
    assert prewarm(client_with(ScriptedMessages(status(529))), Settings()) == []


@pytest.mark.parametrize(
    ("event_id", "reviewed", "tier", "reasons"),
    [
        ("EV-0003", False, "fast", ["clear_event"]),
        ("EV-0003", True, "strong", ["earlier_review"]),
        ("EV-0006", False, "strong", ["carrier_notes"]),
        ("EV-0007", False, "strong", ["unclear_code"]),
        ("EV-0004", False, "strong", ["carrier_notes", "unclear_code"]),
    ],
)
def test_who_answers(event_id: str, reviewed: bool, tier: str, reasons: list[str]) -> None:
    route = first_route(EVENTS[event_id], reviewed_before=reviewed)
    assert (route.tier, route.reasons) == (tier, reasons)


def test_the_route_is_used_and_saved() -> None:
    clear, unclear = RecordingMessages(), RecordingMessages()
    view = start(clear, "EV-0003")
    assert set(models(clear)) == {"small"}
    assert view.findings[0].route and view.findings[0].route.tier == "fast"
    start(unclear, "EV-0007")
    assert set(models(unclear)) == {"large"}


def test_an_earlier_review_of_the_shipment_goes_to_the_strong_model() -> None:
    messages = ScriptedMessages(
        reply(lookup("SH-0003")),
        reply(submit("customs_hold_ordinary_day", recommended_action="needs_human_review")),
        reply(lookup("SH-0003")),
        reply(submit("customs_hold_ordinary_day")),
    )
    with open_runner(messages, Settings(**TWO)) as (runner, _):  # type: ignore[arg-type]
        runner.start(EVENTS["EV-0003"])
        runner.start(EVENTS["EV-0003"])
    assert models(messages) == ["small", "small", "large", "large"]


def reroute_then(action: str) -> ScriptedMessages:
    first = submit("customs_hold_ordinary_day", recommended_action="recommend_reroute")
    second = submit("customs_hold_ordinary_day", recommended_action=action)
    history = lookup("SH-0003")
    return ScriptedMessages(reply(history), reply(first), reply(history), reply(second))


def test_the_strong_model_checks_a_reroute_and_has_the_last_word() -> None:
    messages = reroute_then("escalate_carrier")
    view = start(messages, "EV-0003")
    assert models(messages) == ["small", "small", "large", "large"]
    assert view.result and view.result.recommended_action == "escalate_carrier"
    route = view.findings[0].route
    assert route and route.reasons == ["clear_event", "draft_reroute"]
    # note: both are paid for, so both are counted
    assert len(view.usage) == 4


def test_one_model_for_both_is_not_asked_twice() -> None:
    messages = reroute_then("escalate_carrier")
    view = start(messages, "EV-0003", model_fast="same", model_strong="same")
    assert len(messages.requests) == 2
    assert view.status == "awaiting_approval"


@pytest.mark.parametrize("error", [status(529), status(429), APIConnectionError(request=REQUEST)])
def test_the_strong_model_takes_over_when_the_fast_one_is_down(error: Exception) -> None:
    messages = ScriptedMessages(
        error, reply(lookup("SH-0003")), reply(submit("customs_hold_ordinary_day"))
    )
    view = start(messages, "EV-0003")
    assert models(messages) == ["small", "large", "large"]
    route = view.findings[0].route
    assert route and route.reasons == ["clear_event", "fast_unavailable"]


def test_the_strong_model_is_never_replaced_by_the_fast_one() -> None:
    messages = ScriptedMessages(status(529))
    with pytest.raises(APIStatusError):
        start(messages, "EV-0007")
    assert models(messages) == ["large"]


def test_a_bad_request_is_not_sent_to_another_model() -> None:
    messages = ScriptedMessages(status(400))
    with pytest.raises(APIStatusError):
        start(messages, "EV-0003")
    assert models(messages) == ["small"]


def test_items_really_run_at_the_same_time_and_keep_their_order() -> None:
    # note: breaks after 5 seconds unless all three are inside at once
    together = threading.Barrier(3, timeout=5)

    def work(item: int) -> int:
        together.wait()
        return item * 2

    assert run_parallel(work, [3, 1, 2], limit=3) == [6, 2, 4]


def test_the_limit_holds() -> None:
    lock, now, most = threading.Lock(), 0, 0

    def work(_: int) -> None:
        nonlocal now, most
        with lock:
            now += 1
            most = max(most, now)
        threading.Event().wait(0.02)
        with lock:
            now -= 1

    run_parallel(work, range(8), limit=2)
    assert most == 2


def test_a_repeat_starts_a_new_group() -> None:
    assert without_repeats(["a", "b", "a", "a"], str) == [["a", "b"], ["a"], ["a"]]
    assert without_repeats([], str) == [[]]


@pytest.mark.parametrize("limit", [1, 4])
def test_side_by_side_or_not_the_model_gets_the_same(limit: int) -> None:
    from tests.graph_helpers import call

    days = ("2026-02-17", "2026-02-18", "2026-02-19")
    calls = [
        call("check_customs_calendar", f"c{i}", country_code="CN", date=day)
        for i, day in enumerate(days)
    ]
    case = next(c for c, s in SCRIPTS.items() if s.event_id == "EV-0002")
    messages = ScriptedMessages(
        reply(lookup("SH-0002")), reply(*calls), reply(submit(case, call_id="z"))
    )
    view = start(messages, "EV-0002", max_parallel_lookups=limit)
    results = messages.requests[-1]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["c0", "c1", "c2"]
    assert [day in r["content"] for r, day in zip(results, days, strict=True)] == [True] * 3
    assert [c.input.get("date") for c in view.findings[0].lookups] == [None, *days]
