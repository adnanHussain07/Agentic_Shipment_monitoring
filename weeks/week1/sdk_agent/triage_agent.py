"""Build 1's agent on the Agent SDK, to see what a ready-made loop takes over."""

import argparse
import asyncio
import datetime as dt
import io
import json
import os
import sys
import uuid
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import aclosing, contextmanager
from pathlib import Path
from typing import Any, Literal, get_args

from anthropic.types import StopReason
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKError,
    HookContext,
    HookInput,
    HookMatcher,
    PermissionResult,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    SdkMcpTool,
    SystemMessage,
    ToolPermissionContext,
    ToolUseBlock,
    create_sdk_mcp_server,
    query,
    tool,
)
from claude_agent_sdk.types import HookJSONOutput
from pydantic import BaseModel, JsonValue
from shipdesk_core.fixtures import load_events
from shipdesk_core.metering import (
    BudgetExceeded,
    MissingReason,
    Purpose,
    SessionMeter,
    SessionTotal,
    add_reason_option,
    checked_reason,
    open_live_ledger,
)
from shipdesk_core.paths import repo_root
from shipdesk_core.prompts import TRIAGE_SYSTEM
from shipdesk_core.providers import require_anthropic
from shipdesk_core.redaction import redact
from shipdesk_core.schemas import Contract, ExceptionEvent, ToolError
from shipdesk_core.settings import Settings
from shipdesk_core.tools import TOOLS, call_tool

from weeks.week1.raw_loop.python.agent import NeedsHumanReview
from weeks.week1.sdk_agent.replay import replay

LOG_PATH = repo_root() / "data" / "week1_sdk_tool_calls.jsonl"
SYSTEM_PROMPT = TRIAGE_SYSTEM
SERVER = "shipdesk"
ALLOWED_TOOLS = frozenset(f"mcp__{SERVER}__{t['name']}" for t in TOOLS)
MAX_TURNS = 8
MAX_BUDGET_USD = 0.25

# note: each of these outranks the login or sends requests somewhere else
_AUTH_VARS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_PROFILE",
    "ANTHROPIC_FEDERATION_RULE_ID",
    "ANTHROPIC_ORGANIZATION_ID",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)
# note: what the cli reports as its key source when the auth we asked for is in use
_KEY_SOURCE = {"subscription": "none", "api_key": "ANTHROPIC_API_KEY"}


class AgentRunError(RuntimeError):
    """The run failed before it could give an answer, e.g. login or API trouble."""


class LogEntry(Contract):
    run_id: str
    event_id: str
    logged_at: dt.datetime
    mode: Literal["mock", "live"]
    provider: Literal["anthropic"] = "anthropic"
    model: str
    auth: Literal["subscription", "api_key"] | None


class ToolCallEntry(LogEntry):
    kind: Literal["tool_call"] = "tool_call"
    tool: str
    tool_use_id: str | None
    outcome: Literal["ok", "error", "denied"]
    input: JsonValue
    result: JsonValue


class RunEntry(LogEntry):
    kind: Literal["run"] = "run"
    subtype: str
    requests: int
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    estimated_cost_usd: float | None


def _decode(value: Any) -> Any:
    """Unpack JSON inside strings, or redaction can't see the keys in a tool result."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return value
        return _decode(parsed) if isinstance(parsed, dict | list) else value
    if isinstance(value, dict):
        return {k: _decode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decode(v) for v in value]
    return value


def _is_tool_error(value: Any) -> bool:
    if isinstance(value, dict):
        # note: the sdk may hand the hook the whole mcp result or only its content
        if value.get("isError") or value.get("is_error") or {"error", "retryable"} <= value.keys():
            return True
        return any(_is_tool_error(v) for v in value.values())
    return isinstance(value, list) and any(_is_tool_error(v) for v in value)


class RunLog:
    """Holds the permission callback and hooks, because both write to the same run's log."""

    def __init__(self, event: ExceptionEvent, settings: Settings, path: Path | None = None) -> None:
        self._event_id = event.event_id
        self._settings = settings
        self._path = path or LOG_PATH
        self.run_id = uuid.uuid4().hex
        self._replies: set[str | None] = set()
        self._denied: set[str | None] = set()

    @property
    def requests(self) -> int:
        # note: the sdk's num_turns also counts tool results, so count the replies here
        return len(self._replies)

    def _base(self) -> dict[str, Any]:
        live = self._settings.llm_mode == "live"
        return {
            "run_id": self.run_id,
            "event_id": self._event_id,
            "logged_at": dt.datetime.now(dt.UTC),
            "mode": self._settings.llm_mode,
            "model": self._settings.sdk_model if live else "mock",
            "auth": self._settings.sdk_auth if live else None,
        }

    def _write(self, entry: LogEntry) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(entry.model_dump_json() + "\n")

    def _tool_call(
        self,
        name: str,
        tool_use_id: str | None,
        outcome: Literal["ok", "error", "denied"],
        tool_input: Any,
        result: Any,
    ) -> None:
        self._write(
            ToolCallEntry(
                **self._base(),
                tool=name,
                tool_use_id=tool_use_id,
                outcome=outcome,
                input=redact(_decode(tool_input)),
                result=redact(_decode(result)),
            )
        )

    async def can_use_tool(
        self, name: str, tool_input: dict[str, Any], context: ToolPermissionContext
    ) -> PermissionResult:
        if name in ALLOWED_TOOLS:
            return PermissionResultAllow()
        self._deny(name, context.tool_use_id, tool_input)
        return PermissionResultDeny(
            message=f"{name} is not allowed. This agent can only use its two lookup tools."
        )

    def _deny(self, name: str, tool_use_id: str | None, tool_input: Any) -> None:
        if tool_use_id not in self._denied:
            self._denied.add(tool_use_id)
            self._tool_call(name, tool_use_id, "denied", tool_input, None)

    def on_reply(self, message: AssistantMessage) -> None:
        self._replies.add(message.message_id)
        for block in message.content:
            # note: the cli refuses a tool it doesn't have without asking the callback or the hooks
            if isinstance(block, ToolUseBlock) and block.name not in ALLOWED_TOOLS:
                self._deny(block.name, block.id, block.input)

    async def on_tool_result(
        self, data: HookInput, tool_use_id: str | None, context: HookContext
    ) -> HookJSONOutput:
        if data["hook_event_name"] == "PostToolUse":
            response = _decode(data["tool_response"])
            outcome: Literal["ok", "error"] = "error" if _is_tool_error(response) else "ok"
            self._tool_call(data["tool_name"], tool_use_id, outcome, data["tool_input"], response)
        elif data["hook_event_name"] == "PostToolUseFailure":
            self._tool_call(
                data["tool_name"], tool_use_id, "error", data["tool_input"], data["error"]
            )
        return {}

    def run_finished(self, result: ResultMessage) -> None:
        usage = result.usage or {}
        self._write(
            RunEntry(
                **self._base(),
                subtype=result.subtype,
                requests=self.requests,
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
                cache_creation_input_tokens=usage.get("cache_creation_input_tokens", 0),
                cache_read_input_tokens=usage.get("cache_read_input_tokens", 0),
                estimated_cost_usd=result.total_cost_usd,
            )
        )


def sdk_tool(
    name: str,
    description: str,
    schema: dict[str, Any],
    function: Callable[..., BaseModel] | None = None,
) -> SdkMcpTool[Any]:
    @tool(name, description, schema)
    async def run(args: dict[str, Any]) -> dict[str, Any]:
        outcome: BaseModel
        try:
            outcome = function(**args) if function else call_tool(name, args)
        except Exception:
            # note: without this the sdk sends the exception text to the model
            outcome = ToolError(
                error="upstream_unavailable", message=f"{name} failed.", retryable=True
            )
        return {
            "content": [{"type": "text", "text": outcome.model_dump_json()}],
            "is_error": isinstance(outcome, ToolError),
        }

    return run


SDK_TOOLS = [sdk_tool(t["name"], t["description"], dict(t["input_schema"])) for t in TOOLS]


def build_options(
    settings: Settings, log: RunLog, max_turns: int = MAX_TURNS
) -> ClaudeAgentOptions:
    key = settings.anthropic_api_key
    if settings.sdk_auth == "api_key" and key is None:
        raise ValueError("SDK_AUTH=api_key needs ANTHROPIC_API_KEY. Set it in .env.")
    use_key = settings.sdk_auth == "api_key" and key is not None
    hook = HookMatcher(hooks=[log.on_tool_result])
    return ClaudeAgentOptions(
        model=settings.sdk_model,
        system_prompt=SYSTEM_PROMPT,
        mcp_servers={SERVER: create_sdk_mcp_server(SERVER, tools=SDK_TOOLS)},
        # note: no built-in tools. allowed_tools stays empty, an entry there skips the callback
        tools=[],
        can_use_tool=log.can_use_tool,
        permission_mode="default",
        hooks={"PostToolUse": [hook], "PostToolUseFailure": [hook]},
        max_turns=max_turns,
        max_budget_usd=MAX_BUDGET_USD,
        # note: keep the developer's own settings, skills and mcp servers out of the run
        setting_sources=[],
        skills=[],
        strict_mcp_config=True,
        # note: carrier notes are in the prompt, an "@path" in one must not load a file
        verbatim_prompts=True,
        # note: the saved transcript is not redacted
        extra_args={"no-session-persistence": None},
        env={"ANTHROPIC_API_KEY": key.get_secret_value()} if use_key and key else {},
    )


@contextmanager
def clean_auth_env() -> Iterator[None]:
    """The SDK passes our whole environment on and can't unset a variable, so do it here."""
    saved = {name: os.environ.pop(name) for name in _AUTH_VARS if name in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)


def _check_session(
    data: dict[str, Any], settings: Settings, allowed: Collection[str] = ALLOWED_TOOLS
) -> None:
    """Stop before the first model call if the run has the wrong tools or the wrong bill."""
    extra = set(data.get("tools", [])) - set(allowed)
    if extra:
        raise AgentRunError(f"unexpected tools in the session: {', '.join(sorted(extra))}")
    source = data.get("apiKeySource")
    if source != _KEY_SOURCE[settings.sdk_auth]:
        raise AgentRunError(f"SDK_AUTH={settings.sdk_auth}, but the CLI uses key source {source!r}")


def _session_total(result: ResultMessage, requests: int) -> SessionTotal:
    usage = result.usage or {}
    return SessionTotal(
        requests=requests,
        input_tokens=usage.get("input_tokens", 0),
        cache_write_tokens=usage.get("cache_creation_input_tokens", 0),
        cache_read_tokens=usage.get("cache_read_input_tokens", 0),
        output_tokens=usage.get("output_tokens", 0),
        cost_usd=result.total_cost_usd or 0.0,
    )


def _to_answer(result: ResultMessage, requests: int) -> str | NeedsHumanReview:
    stop: StopReason | None = next(
        (known for known in get_args(StopReason) if known == result.stop_reason), None
    )
    if result.subtype == "error_max_turns":
        return NeedsHumanReview(reason="max_turns", turns=requests, stop_reason=stop)
    if result.subtype == "success" and result.is_error:
        raise AgentRunError(result.result or f"API error {result.api_error_status}")
    answer = (result.result or "").strip()
    if result.subtype == "success" and stop == "end_turn" and answer:
        return answer
    return NeedsHumanReview(reason="incomplete_response", turns=requests, stop_reason=stop)


async def run_session(
    prompt: str,
    options: ClaudeAgentOptions,
    settings: Settings,
    log: RunLog,
    meter: SessionMeter,
    allowed: Collection[str] = ALLOWED_TOOLS,
) -> ResultMessage:
    """The only place that starts a session, so none runs without the checks and the log."""
    total, status = None, None
    try:
        with clean_auth_env():
            async with aclosing(query(prompt=prompt, options=options)) as messages:  # type: ignore[type-var]
                async for message in messages:
                    if isinstance(message, SystemMessage) and message.subtype == "init":
                        _check_session(message.data, settings, allowed)
                    if isinstance(message, AssistantMessage):
                        log.on_reply(message)
                        meter.on_reply(message.message_id, failed=message.error is not None)
                    if isinstance(message, ResultMessage):
                        # note: stop here, after an error result the sdk raises as well
                        log.run_finished(message)
                        total = _session_total(message, log.requests)
                        status = message.api_error_status
                        return message
    finally:
        meter.close(total, status)
    raise AgentRunError("the session ended without a result")


async def run_agent(
    event: ExceptionEvent,
    max_turns: int = MAX_TURNS,
    *,
    settings: Settings | None = None,
    log_path: Path | None = None,
    purpose: Purpose | None = None,
) -> str | NeedsHumanReview:
    settings = settings or Settings()
    log = RunLog(event, settings, log_path)
    if settings.llm_mode == "mock":
        return await replay(event, SDK_TOOLS, SERVER, log, max_turns)
    require_anthropic(settings, "The Agent SDK")
    if purpose is None:
        raise MissingReason("a live session needs a purpose, or nothing would be logged")
    meter = SessionMeter(
        open_live_ledger(settings.sdk_auth),
        model=settings.sdk_model,
        run_id=log.run_id,
        purpose=purpose,
    )
    # note: the cli makes the requests itself, so it only gets as many turns as the limit has left
    options = build_options(settings, log, meter.room(max_turns))
    prompt = f"Triage this exception event:\n{event.model_dump_json()}"
    message = await run_session(prompt, options, settings, log, meter)
    return _to_answer(message, log.requests)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Triage one sample event with the Agent SDK.")
    parser.add_argument("--shipment", required=True, help="shipment ID, e.g. SH-0001")
    parser.add_argument("--max-turns", type=int, default=MAX_TURNS)
    add_reason_option(parser)
    args = parser.parse_args(argv)
    event = next((e for e in load_events().values() if e.shipment_id == args.shipment), None)
    if event is None:
        parser.error(f"no sample event for shipment {args.shipment}")
    if args.max_turns < 1:
        parser.error("--max-turns must be at least 1")

    settings = Settings()
    purpose = Purpose(
        run_name="agent sdk",
        run_reason=checked_reason(parser, args.reason, live=settings.llm_mode == "live"),
        case=event.event_id,
    )
    if settings.llm_mode == "mock":
        print("Mock mode: offline replay, the Agent SDK is not running.", file=sys.stderr)
    else:
        print(f"Agent SDK auth: {settings.sdk_auth}, model: {settings.sdk_model}", file=sys.stderr)
    if isinstance(sys.stdout, io.TextIOWrapper):
        # note: windows consoles may not be utf-8 and the model can return any character
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        result = asyncio.run(run_agent(event, args.max_turns, settings=settings, purpose=purpose))
    except (AgentRunError, BudgetExceeded, ClaudeSDKError, ValueError) as exc:
        print(f"Agent run failed: {exc}", file=sys.stderr)
        return 1
    print(result if isinstance(result, str) else result.model_dump_json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
