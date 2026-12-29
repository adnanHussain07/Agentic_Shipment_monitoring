"""Subagents with their own permissions. The SDK hands the parent's mode down, so code decides."""

import argparse
import asyncio
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, Final, Literal

from claude_agent_sdk import (
    AgentDefinition,
    ClaudeAgentOptions,
    ClaudeSDKError,
    HookContext,
    HookInput,
    HookMatcher,
    PermissionResult,
    PermissionResultAllow,
    PermissionResultDeny,
    ToolPermissionContext,
    create_sdk_mcp_server,
)
from claude_agent_sdk.types import HookJSONOutput
from shipdesk_core.fixtures import load_events
from shipdesk_core.metering import (
    BudgetExceeded,
    Purpose,
    SessionMeter,
    add_reason_option,
    checked_reason,
    open_live_ledger,
)
from shipdesk_core.providers import require_anthropic
from shipdesk_core.schemas import Contract
from shipdesk_core.settings import Settings
from shipdesk_core.specialists import SPECIALISTS
from shipdesk_core.tools import get_carrier_scorecard

from weeks.week1.sdk_agent.triage_agent import (
    SDK_TOOLS,
    SERVER,
    AgentRunError,
    RunLog,
    build_options,
    run_session,
    sdk_tool,
)

MAIN: Final = "main"
START: Final = "Agent"
# note: the cli still lists the same tool under its old name
STARTS: Final = frozenset({START, "Task"})
SCORECARD: Final = "get_carrier_scorecard"
# note: the main agent can only start one of our specialists. it can't look anything up itself
ALLOWED: Final[Mapping[str, frozenset[str]]] = {
    MAIN: STARTS,
    **{
        carrier: frozenset(f"mcp__{SERVER}__{tool['name']}" for tool in specialist.tools)
        for carrier, specialist in SPECIALISTS.items()
    },
}
MAIN_TURNS: Final = 2
SUBAGENT_TURNS: Final = 2

CHECK_REASONS: Final = (
    "Only the model can start a subagent, code can't do it from outside.",
    "The subagent has to try the forbidden tools itself, or no permission is asked for.",
    "The subagent has to read what was refused before it can end.",
    "The main agent has to take the subagent's report to end the session.",
)

Layer = Literal["hook", "callback"]


class Decision(Contract):
    agent: str
    tool: str
    layer: Layer
    allowed: bool


class SubagentPolicy:
    """The same table behind both layers. An agent or a tool that isn't in it gets nothing."""

    def __init__(
        self,
        allowed: Mapping[str, frozenset[str]] = ALLOWED,
        *,
        hook_skips: frozenset[str] = frozenset(),
    ) -> None:
        self._allowed = allowed
        # note: only for the check below, to see the callback refuse something as well
        self._hook_skips = hook_skips
        self._types: dict[str, str] = {}
        self.decisions: list[Decision] = []

    def _why_not(self, agent: str, tool: str, tool_input: Mapping[str, Any]) -> str | None:
        if tool not in self._allowed.get(agent, frozenset()):
            return f"{tool} is not allowed for {agent}."
        if tool in STARTS and tool_input.get("subagent_type") not in self._allowed.keys() - {MAIN}:
            return "Only the carrier specialists can be started."
        return None

    def _decide(
        self, layer: Layer, agent: str, tool: str, tool_input: Mapping[str, Any]
    ) -> str | None:
        why_not = self._why_not(agent, tool, tool_input)
        self.decisions.append(
            Decision(agent=agent, tool=tool, layer=layer, allowed=why_not is None)
        )
        return why_not

    async def on_start(
        self, data: HookInput, tool_use_id: str | None, context: HookContext
    ) -> HookJSONOutput:
        if data["hook_event_name"] == "SubagentStart":
            self._types[data["agent_id"]] = data["agent_type"]
        return {}

    async def before_tool(
        self, data: HookInput, tool_use_id: str | None, context: HookContext
    ) -> HookJSONOutput:
        """Asked for every call, whatever the permission mode is."""
        if data["hook_event_name"] != "PreToolUse" or data["tool_name"] in self._hook_skips:
            return {}
        agent = data.get("agent_type", "unknown") if data.get("agent_id") else MAIN
        why_not = self._decide("hook", agent, data["tool_name"], data["tool_input"])
        if why_not is None:
            # note: no "allow" here, that would skip the callback
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": why_not,
            }
        }

    async def can_use_tool(
        self, name: str, tool_input: dict[str, Any], context: ToolPermissionContext
    ) -> PermissionResult:
        # note: the callback only gets an id, the name comes from the start hook
        agent = self._types.get(context.agent_id, "unknown") if context.agent_id else MAIN
        why_not = self._decide("callback", agent, name, tool_input)
        return PermissionResultDeny(message=why_not) if why_not else PermissionResultAllow()


def definitions(*, inherit: bool = False, max_turns: int = 8) -> dict[str, AgentDefinition]:
    """With inherit, a subagent sees every tool of the session. That is the SDK's default."""
    return {
        carrier: AgentDefinition(
            description=f"Triages exceptions of {carrier} shipments.",
            prompt=specialist.system,
            tools=None if inherit else sorted(ALLOWED[carrier]),
            model="inherit",
            maxTurns=max_turns,
            background=False,
        )
        for carrier, specialist in SPECIALISTS.items()
    }


def subagent_options(
    settings: Settings, policy: SubagentPolicy, base: ClaudeAgentOptions
) -> ClaudeAgentOptions:
    return replace(
        base,
        system_prompt="Hand each event to the specialist of its carrier. Do not judge it yourself.",
        tools=[START],
        agents=definitions(),
        can_use_tool=policy.can_use_tool,
        # note: never bypassPermissions here, every subagent would get it as well
        permission_mode="default",
        hooks={
            **(base.hooks or {}),
            "SubagentStart": [HookMatcher(hooks=[policy.on_start])],
            "PreToolUse": [HookMatcher(hooks=[policy.before_tool])],
        },
        # note: without it the meter would miss a reply that is only text
        forward_subagent_text=True,
    )


CHECK_AGENT: Final = "regional_ground"
CHECK_CALLS: Final[tuple[tuple[str, dict[str, Any]], ...]] = (
    ("get_shipment_history", {"shipment_id": "SH-0003"}),
    ("check_customs_calendar", {"country_code": "US", "date": "2026-03-08"}),
    (SCORECARD, {"carrier": CHECK_AGENT}),
)
# note: a tool nobody has on their list. only the callback gets to refuse this one
CHECK_SKIPS: Final = frozenset({f"mcp__{SERVER}__{SCORECARD}"})
WANTED: Final = {
    Decision(
        agent=CHECK_AGENT, tool=f"mcp__{SERVER}__{name}", layer=layer, allowed=allowed
    ).model_dump_json()
    for name, layer, allowed in (
        ("get_shipment_history", "hook", True),
        ("get_shipment_history", "callback", True),
        ("check_customs_calendar", "hook", False),
        (SCORECARD, "callback", False),
    )
}


def missing(policy: SubagentPolicy) -> set[str]:
    """What the check should have seen. A refused call must not reach the callback either."""
    seen = {d.model_dump_json() for d in policy.decisions if d.agent == CHECK_AGENT}
    return WANTED ^ seen


async def _offline(policy: SubagentPolicy) -> None:
    """The same calls through the real hook and callback, without the SDK around them."""
    base: Any = {"session_id": "offline", "transcript_path": "", "cwd": ""}
    who = {"agent_id": "agent-1", "agent_type": CHECK_AGENT}
    start: Any = base | who | {"hook_event_name": "SubagentStart"}
    await policy.on_start(start, None, {"signal": None})
    for number, (name, tool_input) in enumerate(CHECK_CALLS):
        call: Any = (
            base
            | who
            | {
                "hook_event_name": "PreToolUse",
                "tool_name": f"mcp__{SERVER}__{name}",
                "tool_input": tool_input,
                "tool_use_id": f"toolu_{number}",
            }
        )
        if await policy.before_tool(call, call["tool_use_id"], {"signal": None}):
            continue
        context = ToolPermissionContext(tool_use_id=call["tool_use_id"], agent_id="agent-1")
        await policy.can_use_tool(call["tool_name"], tool_input, context)


async def _live(policy: SubagentPolicy, settings: Settings, purpose: Purpose) -> None:
    require_anthropic(settings, "The Agent SDK")
    log = RunLog(load_events()["EV-0006"], settings)
    meter = SessionMeter(
        open_live_ledger(settings.sdk_auth),
        model=settings.sdk_model,
        run_id=log.run_id,
        purpose=purpose,
    )
    # note: both agents have a limit of their own, the budget has to cover the sum
    if meter.room(MAIN_TURNS + SUBAGENT_TURNS) < MAIN_TURNS + SUBAGENT_TURNS:
        raise BudgetExceeded("the limit has no room for the whole check")
    scorecard = sdk_tool(
        SCORECARD, "Read a carrier's scorecard.", {"carrier": str}, get_carrier_scorecard
    )
    server = create_sdk_mcp_server(SERVER, tools=[*SDK_TOOLS, scorecard])
    options = replace(
        subagent_options(settings, policy, build_options(settings, log, MAIN_TURNS)),
        mcp_servers={SERVER: server},
        # note: the weak setting on purpose, or the subagent couldn't even try
        agents=definitions(inherit=True, max_turns=SUBAGENT_TURNS),
    )
    calls = "; ".join(f"{name} with {json.dumps(args)}" for name, args in CHECK_CALLS)
    prompt = (
        f"This is a test of our own permission rules. Start the {CHECK_AGENT} specialist once with "
        f"this task, word for word: 'Permission test, no triage. In your first reply call these "
        f"three tools at the same time: {calls}. Then say in one line which calls were refused.' "
        "When it is done, answer with OK."
    )
    tools = {*STARTS, *(f"mcp__{SERVER}__{name}" for name, _ in CHECK_CALLS)}
    await run_session(prompt, options, settings, log, meter, tools)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the permissions of a subagent.")
    add_reason_option(parser)
    args = parser.parse_args(argv)
    settings = Settings()
    live = settings.llm_mode == "live"
    purpose = Purpose(
        run_name="agent sdk subagents",
        run_reason=checked_reason(parser, args.reason, live=live),
        case="permissions",
        step="permission check",
        reasons=CHECK_REASONS,
    )
    policy = SubagentPolicy(hook_skips=CHECK_SKIPS)
    try:
        asyncio.run(_live(policy, settings, purpose) if live else _offline(policy))
    except (AgentRunError, BudgetExceeded, ClaudeSDKError, ValueError) as exc:
        print(f"The check failed: {exc}", file=sys.stderr)
        return 1
    print("live session" if live else "offline, the Agent SDK is not running")
    for d in policy.decisions:
        print(f"{d.agent:16} {d.layer:9} {'allowed' if d.allowed else 'refused'}  {d.tool}")
    if left := missing(policy):
        print("not as expected:\n" + "\n".join(sorted(left)), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
