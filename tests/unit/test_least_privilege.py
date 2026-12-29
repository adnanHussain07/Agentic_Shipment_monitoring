"""Every agent gets the tools it needs and nothing else, checked in code."""

from typing import Any

import pytest
from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny, ToolPermissionContext
from shipdesk_core.schemas import CarrierId, ToolError
from shipdesk_core.settings import Settings
from shipdesk_core.specialists import SPECIALISTS
from shipdesk_core.tools import DISPATCH, ToolOutcome, call_tool

from app.graph.carrier_agents import triage
from app.mcp_server.tools import SERVER_TOOLS
from tests.graph_helpers import EVENTS, ScriptedMessages, call, client_with, reply, submit
from weeks.week1.sdk_agent import subagents
from weeks.week1.sdk_agent.subagents import (
    ALLOWED,
    MAIN,
    START,
    STARTS,
    SubagentPolicy,
    definitions,
    subagent_options,
)
from weeks.week1.sdk_agent.triage_agent import RunLog, build_options

HISTORY = "mcp__shipdesk__get_shipment_history"
CALENDAR = "mcp__shipdesk__check_customs_calendar"
BY_CARRIER = {"dhl": "EV-0003", "maersk": "EV-0002", "regional_ground": "EV-0006"}
EVERY_TOOL = sorted({*DISPATCH, *SERVER_TOOLS, "get_carrier_scorecard", "Bash", "made_up"})


class CountingTools:
    def __init__(self) -> None:
        self.used: list[str] = []

    def lookup(self, name: str, tool_input: object) -> ToolOutcome:
        self.used.append(name)
        return call_tool(name, tool_input)

    def notify(self, request: object) -> ToolError:
        raise AssertionError("no specialist may send anything")


@pytest.mark.parametrize("tool", EVERY_TOOL)
@pytest.mark.parametrize("carrier", list(SPECIALISTS))
def test_a_specialist_only_reaches_its_own_tools(carrier: CarrierId, tool: str) -> None:
    arguments = {"shipment_id": "SH-0003", "country_code": "US", "date": "2026-03-08"}
    messages = ScriptedMessages(
        reply(call(tool, **arguments)), reply(submit("customs_hold_ordinary_day"))
    )
    tools = CountingTools()
    specialist, event = SPECIALISTS[carrier], EVENTS[BY_CARRIER[carrier]]
    triage(specialist, event, [], client_with(messages), Settings(), tools)
    allowed = tool in {t["name"] for t in specialist.tools}
    assert tools.used == ([tool] if allowed else [])


def hook_input(tool: str, agent: str | None = None, **tool_input: Any) -> Any:
    who = {"agent_id": "a1", "agent_type": agent} if agent else {}
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, **who}


async def ask_hook(policy: SubagentPolicy, data: Any) -> bool:
    answer: Any = await policy.before_tool(data, "t", {"signal": None})
    # note: an "allow" from the hook would skip the callback, so it may only refuse or stay silent
    if not answer:
        return True
    assert answer["hookSpecificOutput"]["permissionDecision"] == "deny"
    return False


async def ask_callback(
    policy: SubagentPolicy, tool: str, agent: str | None = None, **tool_input: Any
) -> bool:
    if agent:
        start: Any = {"hook_event_name": "SubagentStart", "agent_id": "a1", "agent_type": agent}
        await policy.on_start(start, None, {"signal": None})
    context = ToolPermissionContext(tool_use_id="t", agent_id="a1" if agent else None)
    answer = await policy.can_use_tool(tool, tool_input, context)
    assert isinstance(answer, PermissionResultAllow | PermissionResultDeny)
    return isinstance(answer, PermissionResultAllow)


@pytest.mark.parametrize(
    ("agent", "tool", "allowed"),
    [
        ("dhl", HISTORY, True),
        ("dhl", CALENDAR, True),
        ("regional_ground", HISTORY, True),
        ("regional_ground", CALENDAR, False),
        ("regional_ground", "Bash", False),
        ("dhl", START, False),  # no subagents of subagents
        ("general-purpose", HISTORY, False),
        (None, HISTORY, False),  # the main agent hands work on, it looks nothing up
    ],
)
async def test_both_layers_follow_the_same_table(
    agent: str | None, tool: str, allowed: bool
) -> None:
    assert await ask_hook(SubagentPolicy(), hook_input(tool, agent)) is allowed
    assert await ask_callback(SubagentPolicy(), tool, agent) is allowed


@pytest.mark.parametrize(
    ("kind", "allowed"), [("dhl", True), ("general-purpose", False), (MAIN, False), (None, False)]
)
async def test_only_our_specialists_can_be_started(kind: str | None, allowed: bool) -> None:
    data = {"subagent_type": kind} if kind else {}
    for name in STARTS:
        assert await ask_hook(SubagentPolicy(), hook_input(name, **data)) is allowed
        assert await ask_callback(SubagentPolicy(), name, **data) is allowed


async def test_a_subagent_nobody_announced_gets_nothing() -> None:
    context = ToolPermissionContext(tool_use_id="t", agent_id="stranger")
    answer = await SubagentPolicy().can_use_tool(HISTORY, {}, context)
    assert isinstance(answer, PermissionResultDeny)


def test_the_options_leave_no_way_around() -> None:
    settings = Settings()
    policy = SubagentPolicy()
    base = build_options(settings, RunLog(EVENTS["EV-0006"], settings))
    options = subagent_options(settings, policy, base)
    # note: a subagent gets the parent's mode, so the parent must not have a loose one
    assert options.permission_mode == "default"
    assert options.allowed_tools == []
    assert options.tools == [START]
    assert options.can_use_tool == policy.can_use_tool
    assert options.hooks
    assert options.hooks["PreToolUse"][0].matcher is None
    assert options.hooks["PreToolUse"][0].hooks == [policy.before_tool]
    assert options.agents
    for carrier, agent in options.agents.items():
        assert set(agent.tools or []) == ALLOWED[carrier]
        assert agent.permissionMode is None


def test_without_a_list_a_subagent_would_inherit_everything() -> None:
    assert all(agent.tools is None for agent in definitions(inherit=True).values())
    assert all(agent.tools for agent in definitions().values())


def test_the_offline_check_passes(capsys: pytest.CaptureFixture[str]) -> None:
    assert subagents.main([]) == 0
    assert "the Agent SDK is not running" in capsys.readouterr().out


def test_the_check_notices_a_policy_that_lets_everything_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(SubagentPolicy, "_why_not", lambda *_: None)
    assert subagents.main([]) == 1
