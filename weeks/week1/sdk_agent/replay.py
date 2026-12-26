"""Offline stand-in for the SDK session, which can't run against our mock client."""

from collections.abc import Sequence
from typing import Any, Protocol

from claude_agent_sdk import (
    HookContext,
    HookInput,
    PermissionResult,
    PermissionResultAllow,
    SdkMcpTool,
    ToolPermissionContext,
)
from claude_agent_sdk.types import HookJSONOutput
from shipdesk_core.llm import MockAnthropic, load_mock_scripts
from shipdesk_core.schemas import ExceptionEvent

from weeks.week1.raw_loop.python.agent import NeedsHumanReview


class Callbacks(Protocol):
    async def can_use_tool(
        self, name: str, tool_input: dict[str, Any], context: ToolPermissionContext
    ) -> PermissionResult: ...

    async def on_tool_result(
        self, data: HookInput, tool_use_id: str | None, context: HookContext
    ) -> HookJSONOutput: ...


async def replay(
    event: ExceptionEvent,
    tools: Sequence[SdkMcpTool[Any]],
    server: str,
    callbacks: Callbacks,
    max_turns: int,
) -> str | NeedsHumanReview:
    """Push the scripted calls through the real callback, tools and hook, then answer."""
    handlers = {t.name: t.handler for t in tools}
    script = next((s for s in load_mock_scripts() if s.event_id == event.event_id), None)
    turns = script.turns if script else []
    for number, turn in enumerate(turns[:max_turns], start=1):
        for index, call in enumerate(turn.tool_calls):
            name = f"mcp__{server}__{call.name}"
            call_id = f"toolu_replay_{number}_{index}"
            tool_input: dict[str, Any] = dict(call.input)
            context = ToolPermissionContext(tool_use_id=call_id)
            decision = await callbacks.can_use_tool(name, tool_input, context)
            if not isinstance(decision, PermissionResultAllow):
                continue
            result = await handlers[call.name](tool_input)
            data: HookInput = {
                "hook_event_name": "PostToolUse",
                "session_id": "replay",
                "transcript_path": "",
                "cwd": "",
                "tool_name": name,
                "tool_input": tool_input,
                "tool_response": result["content"],
                "tool_use_id": call_id,
            }
            await callbacks.on_tool_result(data, call_id, {"signal": None})
    if len(turns) >= max_turns:
        return NeedsHumanReview(reason="max_turns", turns=max_turns, stop_reason="tool_use")
    # note: with no tools offered the mock goes straight to its scripted answer
    reply = MockAnthropic().messages.create(
        model="mock",
        max_tokens=1024,
        messages=[{"role": "user", "content": f"{event.event_id} {event.shipment_id}"}],
    )
    return "".join(b.text for b in reply.content if b.type == "text")
