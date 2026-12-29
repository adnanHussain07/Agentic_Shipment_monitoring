import copy
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from langsmith.utils import tracing_is_enabled
from shipdesk_core.llm import MockScript
from shipdesk_core.schemas import Contract, ToolError
from shipdesk_core.settings import Settings

from app.graph import approval
from app.graph.checkpointer import Persistence, serializer
from app.graph.executor import ActionUnavailable, make_executor
from app.graph.runner import RunRefused
from app.graph.state import TriageState
from app.storage import CaseStore, ThreadBusy
from app.tools.gateway import InProcessTools
from app.tools.messages import customer_message
from tests.graph_helpers import (
    ANSWERED,
    EVENTS,
    SCRIPTS,
    RecordingMessages,
    ScriptedMessages,
    call,
    lookup,
    open_runner,
    reply,
    submit,
)

REROUTE = "EV-0007"
TAINTED_MESSAGE = "EV-0014"


def rows(persistence: Persistence, table: str) -> list[dict[str, Any]]:
    return persistence.store._db.run(f"SELECT * FROM {table}", {})  # noqa: S608


@pytest.mark.parametrize("script", SCRIPTS.values(), ids=SCRIPTS.keys())
def test_only_reroutes_and_tainted_messages_wait(script: MockScript) -> None:
    assert script.event_id
    with open_runner() as (runner, _):
        view = runner.start(EVENTS[script.event_id])
    waits = script.event_id in (REROUTE, "EV-0025", "EV-0031", TAINTED_MESSAGE)
    assert view.status == ("awaiting_approval" if waits else "finished")
    assert (view.approval is not None) is waits
    assert len(view.findings) == 1
    if script.case not in ANSWERED:
        assert view.findings[0].review_reason == "injection_detected"
        return
    assert view.result == script.final


def test_an_approved_reroute_is_only_a_stub() -> None:
    with open_runner() as (runner, persistence):
        paused = runner.start(EVENTS[REROUTE])
        done = runner.resume(paused.thread_id, "approved", "Sam")
        [item] = persistence.store.outbox(paused.thread_id)
        [case] = rows(persistence, "cases")
    assert done.status == "finished"
    assert done.decision and (done.decision.decision, done.decision.by) == ("approved", "Sam")
    assert done.execution and done.execution.status == "recorded_stub"
    assert item.kind == "reroute_stub"
    assert "no carrier was contacted" in item.message
    assert (case["human_decision"], case["decided_by"]) == ("approved", "Sam")
    assert case["decided_at"]


@pytest.mark.parametrize("event_id", [REROUTE, TAINTED_MESSAGE])
def test_a_rejected_action_writes_nothing_to_the_outbox(event_id: str) -> None:
    with open_runner() as (runner, persistence):
        paused = runner.start(EVENTS[event_id])
        done = runner.resume(paused.thread_id, "rejected", "Sam")
        assert rows(persistence, "outbox") == []
        [case] = rows(persistence, "cases")
    assert done.status == "finished"
    assert done.execution is None
    assert (case["human_decision"], case["decided_by"]) == ("rejected", "Sam")


def test_a_clean_message_is_queued_from_the_template() -> None:
    with open_runner() as (runner, persistence):
        view = runner.start(EVENTS["EV-0009"])
        [item] = persistence.store.outbox(view.thread_id)
    assert view.tainted is False
    assert view.execution and view.execution.status == "queued"
    assert item.message == customer_message("SH-0009", "carrier_delay")
    assert view.result and view.result.reasoning not in item.message


def test_a_message_without_the_shipment_history_is_not_sent() -> None:
    """An untainted message needs no approval, so nobody else would stop it."""
    messages = ScriptedMessages(
        reply(call("check_customs_calendar", country_code="US", date="2026-02-10")),
        reply(submit("port_congestion_delay")),
    )
    with open_runner(messages) as (runner, persistence):
        view = runner.start(EVENTS["EV-0009"])
        assert rows(persistence, "outbox") == []
    assert view.tainted is False
    assert view.findings[0].review_reason == "no_shipment_history"
    assert view.result and view.result.recommended_action == "needs_human_review"


def test_the_number_of_parallel_runs_is_capped() -> None:
    lock = threading.Lock()
    active = peak = 0

    class Counting(RecordingMessages):
        def create(self, **kwargs: Any) -> Any:
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with lock:
                active -= 1
            return super().create(**kwargs)

    with (
        open_runner(Counting(), Settings(max_parallel_runs=2)) as (runner, _),
        ThreadPoolExecutor(6) as pool,
    ):
        views = list(pool.map(lambda _: runner.start(EVENTS["EV-0003"]), range(6)))
    assert [v.status for v in views] == ["finished"] * 6
    assert peak == 2


def test_an_escalation_stays_on_the_case() -> None:
    with open_runner() as (runner, persistence):
        view = runner.start(EVENTS["EV-0003"])
        assert rows(persistence, "outbox") == []
        [case] = rows(persistence, "cases")
    assert view.execution and view.execution.status == "recorded"
    assert "escalate_carrier" in case["execution"]


def test_nothing_happens_before_the_interrupt(monkeypatch: pytest.MonkeyPatch) -> None:
    """LangGraph runs the approval node again on resume, so its first half runs twice."""
    seen: list[object] = []
    real = approval.interrupt

    def spy(value: object) -> object:
        seen.append(value)
        return real(value)

    monkeypatch.setattr(approval, "interrupt", spy)
    with open_runner() as (runner, persistence):
        paused = runner.start(EVENTS[REROUTE])
        assert rows(persistence, "cases") == rows(persistence, "outbox") == []
        runner.resume(paused.thread_id, "approved", "Sam")
        assert len(rows(persistence, "outbox")) == len(rows(persistence, "cases")) == 1
    assert len(seen) == 2
    assert seen[0] == seen[1]


def test_the_approval_node_does_not_touch_its_input(monkeypatch: pytest.MonkeyPatch) -> None:
    class Paused(Exception):
        pass

    def pause(value: object) -> object:
        raise Paused

    monkeypatch.setattr(approval, "interrupt", pause)
    state: TriageState = {
        "event": EVENTS[REROUTE],
        "triage_result": SCRIPTS["cold_chain_severe"].final,
        "tainted": True,
    }
    before = copy.deepcopy(state)
    with pytest.raises(Paused):
        approval.human_approval_node(state)
    assert state == before


@pytest.mark.parametrize(
    ("decision", "by"),
    [("maybe", "Sam"), ("APPROVED", "Sam"), ("", "Sam"), ("approved", ""), ("approved", "  ")],
)
def test_resume_only_takes_a_clear_decision(decision: str, by: str) -> None:
    with open_runner() as (runner, persistence):
        paused = runner.start(EVENTS[REROUTE])
        with pytest.raises(RunRefused, match="approved or rejected"):
            runner.resume(paused.thread_id, decision, by)
        assert runner.view(paused.thread_id).status == "awaiting_approval"
        assert rows(persistence, "outbox") == []


@pytest.mark.parametrize("first", ["approved", "rejected"])
@pytest.mark.parametrize("second", ["approved", "rejected"])
def test_a_second_decision_is_refused(first: str, second: str) -> None:
    with open_runner() as (runner, persistence):
        paused = runner.start(EVENTS[REROUTE])
        done = runner.resume(paused.thread_id, first, "Sam")
        with pytest.raises(RunRefused, match="not waiting"):
            runner.resume(paused.thread_id, second, "Kim")
        assert runner.view(paused.thread_id) == done
        assert len(rows(persistence, "outbox")) == (first == "approved")


def test_resume_needs_a_run_that_waits() -> None:
    with open_runner() as (runner, _):
        with pytest.raises(RunRefused, match="no run"):
            runner.resume("unknown", "approved", "Sam")
        with pytest.raises(RunRefused, match="no run"):
            runner.view("unknown")
        finished = runner.start(EVENTS["EV-0001"])
        with pytest.raises(RunRefused, match="not waiting"):
            runner.resume(finished.thread_id, "approved", "Sam")


def test_a_thread_is_never_used_twice() -> None:
    with open_runner() as (runner, _):
        view = runner.start(EVENTS["EV-0001"], "t1")
        with pytest.raises(RunRefused, match="already exists"):
            runner.start(EVENTS[REROUTE], "t1")
        assert runner.view("t1") == view


def test_a_busy_thread_is_refused() -> None:
    with open_runner() as (runner, persistence):
        paused = runner.start(EVENTS[REROUTE])
        with persistence.store.thread_lock(paused.thread_id), pytest.raises(ThreadBusy):
            runner.resume(paused.thread_id, "approved", "Sam")
        assert runner.resume(paused.thread_id, "approved", "Sam").status == "finished"


def test_a_model_failure_can_be_continued() -> None:
    messages = ScriptedMessages(
        RuntimeError("api down"),
        reply(lookup("SH-0007")),
        reply(submit("cold_chain_severe")),
    )
    with open_runner(messages) as (runner, _):
        with pytest.raises(RuntimeError, match="api down"):
            runner.start(EVENTS[REROUTE], "t1")
        assert runner.view("t1").status == "unfinished"
        assert runner.carry_on("t1").status == "awaiting_approval"
        with pytest.raises(RunRefused, match="waiting for a decision"):
            runner.carry_on("t1")
        runner.resume("t1", "approved", "Sam")
        with pytest.raises(RunRefused, match="already finished"):
            runner.carry_on("t1")


def test_a_crash_after_the_action_does_not_repeat_it(monkeypatch: pytest.MonkeyPatch) -> None:
    real = CaseStore.add_to_outbox

    def crash_after_write(self: CaseStore, item: Any) -> None:
        real(self, item)
        raise RuntimeError("killed")

    with open_runner() as (runner, persistence):
        paused = runner.start(EVENTS[REROUTE])
        with monkeypatch.context() as patch:
            patch.setattr(CaseStore, "add_to_outbox", crash_after_write)
            with pytest.raises(RuntimeError, match="killed"):
                runner.resume(paused.thread_id, "approved", "Sam")
        with pytest.raises(RunRefused, match="not waiting"):
            runner.resume(paused.thread_id, "rejected", "Kim")
        done = runner.carry_on(paused.thread_id)
        assert done.decision and done.decision.by == "Sam"
        assert len(rows(persistence, "outbox")) == 1


def test_a_message_that_could_not_be_sent_is_sent_later(monkeypatch: pytest.MonkeyPatch) -> None:
    down = ToolError(error="upstream_unavailable", message="notify failed.", retryable=True)
    with open_runner() as (runner, persistence):
        paused = runner.start(EVENTS[TAINTED_MESSAGE])
        with monkeypatch.context() as patch:
            patch.setattr(InProcessTools, "notify", lambda *_: down)
            with pytest.raises(ActionUnavailable):
                runner.resume(paused.thread_id, "approved", "Sam")
        assert runner.view(paused.thread_id).status == "unfinished"
        done = runner.carry_on(paused.thread_id)
        assert done.execution and done.execution.status == "queued"
        assert len(rows(persistence, "outbox")) == 1


@pytest.mark.parametrize("action", ["no_action", "needs_human_review"])
def test_the_executor_refuses_anything_else(action: str) -> None:
    result = SCRIPTS["cold_chain_severe"].final.model_copy(update={"recommended_action": action})
    with open_runner() as (_, persistence), pytest.raises(ValueError, match="not something"):
        execute = make_executor(persistence.store, InProcessTools(persistence))
        execute({"triage_result": result, "thread_id": "t1"})


def test_langsmith_never_gets_shipment_data(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    seen: list[object] = []

    class Watching(RecordingMessages):
        def create(self, **kwargs: Any) -> Any:
            seen.append(tracing_is_enabled())
            return super().create(**kwargs)

    with open_runner(Watching()) as (runner, _):
        runner.start(EVENTS["EV-0001"])
    assert seen
    assert not any(seen)


class NotOurs(Contract):
    text: str


def test_a_checkpoint_only_loads_our_own_types(caplog: pytest.LogCaptureFixture) -> None:
    serde = serializer()
    event = EVENTS[REROUTE]
    assert serde.loads_typed(serde.dumps_typed(event)) == event
    with caplog.at_level(logging.ERROR):
        loaded = serde.loads_typed(serde.dumps_typed(NotOurs(text="x")))
    assert not isinstance(loaded, NotOurs)
