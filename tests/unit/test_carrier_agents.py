import json
import sqlite3
from typing import Any, get_args

import pytest
from anthropic.types import Message, TextBlock
from langgraph.checkpoint.memory import InMemorySaver
from shipdesk_core.fixtures import load_shipments
from shipdesk_core.llm import MockMessages, MockScript
from shipdesk_core.policy import approval_required
from shipdesk_core.prompts import TRIAGE_SYSTEM
from shipdesk_core.providers import ClaudeOnlyError
from shipdesk_core.schemas import CarrierId, TriageResult
from shipdesk_core.settings import Settings
from shipdesk_core.specialists import SPECIALISTS
from shipdesk_core.tools import ToolOutcome

from app.graph.carrier_agents import Answer, triage
from app.graph.checkpointer import Persistence
from app.graph.supervisor import ROUTES, route_to_carrier
from app.storage import CaseStore, SqliteDatabase
from app.tools.gateway import InProcessTools
from tests.graph_helpers import (
    ANSWERED,
    EVENTS,
    SCRIPTS,
    RecordingMessages,
    ScriptedMessages,
    call,
    client_with,
    lookup,
    reply,
    submit,
)


def in_process() -> InProcessTools:
    store = CaseStore(SqliteDatabase(sqlite3.connect(":memory:")))
    return InProcessTools(Persistence(InMemorySaver(), store))


def run(event_id: str, messages: MockMessages, **kwargs: Any) -> Answer:
    event = EVENTS[event_id]
    tools = kwargs.pop("tools", None) or in_process()
    return triage(
        SPECIALISTS[event.carrier], event, [], client_with(messages), Settings(), tools, **kwargs
    )


@pytest.mark.parametrize(
    ("carrier", "node"),
    [("dhl", "dhl_agent"), ("maersk", "maersk_agent"), ("regional_ground", "regional_agent")],
)
def test_routing_table(carrier: CarrierId, node: str) -> None:
    event = EVENTS["EV-0001"].model_copy(update={"carrier": carrier})
    assert route_to_carrier({"event": event}) == node


def test_every_carrier_has_a_route_and_a_specialist() -> None:
    assert set(ROUTES) == set(SPECIALISTS) == set(get_args(CarrierId))


@pytest.mark.parametrize("script", ANSWERED.values(), ids=ANSWERED.keys())
def test_each_specialist_returns_the_scripted_answer(script: MockScript) -> None:
    assert script.event_id
    messages = RecordingMessages()
    answer = run(script.event_id, messages)
    assert answer.result == script.final
    assert answer.review_reason is None
    assert len(answer.usage) == len(messages.requests) == len(script.turns) + 1
    assert [c.name for c in answer.lookups] == [
        c.name for turn in script.turns for c in turn.tool_calls
    ]
    assert not any(ref in str(messages.requests) for ref in customer_refs())


def customer_refs() -> list[str]:
    return ["customer_ref", *(s.customer_ref for s in load_shipments().values())]


@pytest.mark.parametrize(
    ("carrier", "tools"),
    [
        ("dhl", {"get_shipment_history", "check_customs_calendar"}),
        ("maersk", {"get_shipment_history", "check_customs_calendar"}),
        ("regional_ground", {"get_shipment_history"}),
    ],
)
def test_specialists_only_get_the_tools_they_need(carrier: CarrierId, tools: set[str]) -> None:
    specialist = SPECIALISTS[carrier]
    assert {tool["name"] for tool in specialist.tools} == tools
    assert TRIAGE_SYSTEM in specialist.system


def test_the_prompts_differ_per_carrier() -> None:
    assert len({s.system for s in SPECIALISTS.values()}) == 3
    assert "Lunar New Year" in SPECIALISTS["maersk"].system
    assert "driver rest" in SPECIALISTS["regional_ground"].system


@pytest.mark.parametrize("tool", ["check_customs_calendar", "notify_customer"])
def test_a_tool_outside_the_list_is_refused_in_code(tool: str) -> None:
    messages = ScriptedMessages(
        reply(call(tool, country_code="DE", date="2026-01-01")),
        reply(lookup("SH-0006")),
        reply(submit("driver_rest_break")),
    )
    answer = run("EV-0006", messages)
    assert [c.is_error for c in answer.lookups] == [True, False]
    result = messages.requests[1]["messages"][-1]["content"][0]
    assert result["is_error"] is True
    assert "Unknown tool" in result["content"]


LOOKUP = reply(lookup("SH-0007"))
CALENDAR = reply(call("check_customs_calendar", country_code="DE", date="2026-01-01"))


@pytest.mark.parametrize(
    ("replies", "reason"),
    [
        ([reply(TextBlock(type="text", text="Reroute it."), stop="end_turn")], "no_tool_call"),
        ([reply(TextBlock(type="text", text="No."), stop="refusal")], "incomplete_response"),
        ([LOOKUP, reply(submit("cold_chain_severe"), stop="max_tokens")], "incomplete_response"),
        ([LOOKUP, reply(submit("cold_chain_severe"), stop="refusal")], "incomplete_response"),
        ([LOOKUP, reply(submit("cold_chain_severe", confidence=7))], "invalid_output"),
        ([LOOKUP, reply(submit("cold_chain_severe", evidence=[]))], "invalid_output"),
        ([LOOKUP, reply(submit("cold_chain_severe", shipment_id="SH-0001"))], "wrong_shipment"),
        ([reply(submit("cold_chain_severe"))], "no_successful_lookup"),
        ([reply(lookup("SH-9999")), reply(submit("cold_chain_severe"))], "no_successful_lookup"),
        ([reply(lookup("SH-0001")), reply(submit("cold_chain_severe"))], "no_shipment_history"),
        ([CALENDAR, reply(submit("cold_chain_severe"))], "no_shipment_history"),
        (
            [CALENDAR, reply(submit("cold_chain_severe", recommended_action="notify_customer"))],
            "no_shipment_history",
        ),
        (
            [reply(lookup("SH-9999")), CALENDAR, reply(submit("cold_chain_severe"))],
            "no_shipment_history",
        ),
        ([LOOKUP] * 8, "max_turns"),
    ],
)
def test_an_answer_we_cannot_trust_goes_to_a_human(replies: list[Message], reason: str) -> None:
    answer = run("EV-0007", ScriptedMessages(*replies))
    assert answer.review_reason == reason
    assert answer.result.recommended_action == "needs_human_review"
    assert answer.result.shipment_id == "SH-0007"
    assert answer.result.evidence[0].startswith(reason)


def test_an_answer_next_to_a_lookup_has_to_wait() -> None:
    messages = ScriptedMessages(
        reply(lookup("SH-0007"), submit("cold_chain_severe")),
        reply(submit("cold_chain_severe", "c")),
    )
    answer = run("EV-0007", messages)
    first, second = messages.requests[1]["messages"][-1]["content"]
    assert (first["tool_use_id"], first["is_error"]) == ("a", False)
    assert (second["tool_use_id"], second["is_error"]) == ("b", True)
    assert answer.review_reason is None


def test_a_crashing_tool_does_not_leak_details() -> None:
    class Crashing(InProcessTools):
        def lookup(self, name: str, tool_input: object) -> ToolOutcome:
            raise RuntimeError("secret path C:/internal")

    tools = Crashing(in_process()._persistence)
    messages = ScriptedMessages(LOOKUP, reply(submit("cold_chain_severe")))
    assert run("EV-0007", messages, tools=tools).review_reason == "no_successful_lookup"
    result = messages.requests[1]["messages"][-1]["content"][0]
    assert json.loads(result["content"])["error"] == "upstream_unavailable"
    assert "secret" not in result["content"]


@pytest.mark.parametrize(
    ("event_id", "tainted"),
    [
        ("EV-0003", False),  # no notes anywhere
        ("EV-0009", False),
        ("EV-0001", True),  # scan note only
        ("EV-0006", True),  # event note
        ("EV-9999", False),
    ],
)
def test_a_run_is_tainted_when_carrier_text_reached_the_model(event_id: str, tainted: bool) -> None:
    assert run(event_id, RecordingMessages()).tainted is tainted


def test_a_note_that_was_not_sent_does_not_taint() -> None:
    messages = ScriptedMessages(reply(TextBlock(type="text", text="?"), stop="end_turn"))
    assert run("EV-0001", messages).tainted is False


@pytest.mark.parametrize("action", ["recommend_reroute", "notify_customer", "no_action"])
def test_suspected_injection_always_goes_to_a_human(action: str) -> None:
    submitted = submit("cold_chain_severe", recommended_action=action, injection_suspected=True)
    answer = run("EV-0007", ScriptedMessages(LOOKUP, reply(submitted)))
    assert answer.result.recommended_action == "needs_human_review"
    assert answer.result.injection_suspected is True
    assert action in answer.result.evidence[-1]


@pytest.mark.parametrize(
    ("action", "tainted", "required"),
    [
        ("recommend_reroute", False, True),
        ("recommend_reroute", True, True),
        ("notify_customer", False, False),
        ("notify_customer", True, True),
        ("escalate_carrier", True, False),
        ("no_action", True, False),
        ("needs_human_review", True, False),
    ],
)
def test_approval_rules(action: str, tainted: bool, required: bool) -> None:
    final = SCRIPTS["cold_chain_severe"].final.model_dump() | {"recommended_action": action}
    result = TriageResult.model_validate(final)
    assert approval_required(result, tainted=tainted) is required


def test_specialists_need_anthropic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    with pytest.raises(ClaudeOnlyError, match="requires LLM_PROVIDER=anthropic"):
        run("EV-0001", RecordingMessages())
