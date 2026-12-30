import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    SystemMessage,
    ToolPermissionContext,
    ToolUseBlock,
)
from pydantic import SecretStr
from shipdesk_core import metering
from shipdesk_core.fixtures import load_events
from shipdesk_core.llm import MockScript, load_mock_scripts
from shipdesk_core.metering import CallRecord, MissingReason, Purpose
from shipdesk_core.providers import ClaudeOnlyError
from shipdesk_core.schemas import ToolError, TriageResult
from shipdesk_core.settings import Settings
from shipdesk_core.tools import TOOLS, call_tool

from weeks.week1.raw_loop.python.agent import SYSTEM, NeedsHumanReview
from weeks.week1.sdk_agent import triage_agent
from weeks.week1.sdk_agent.triage_agent import (
    ALLOWED_TOOLS,
    SDK_TOOLS,
    SYSTEM_PROMPT,
    AgentRunError,
    RunLog,
    build_options,
    clean_auth_env,
    main,
    run_agent,
)

EVENTS = load_events()
HISTORY = "mcp__shipdesk__get_shipment_history"
KEY = "sdk-test-key"


def live(**extra: Any) -> Settings:
    return Settings(llm_mode="live", anthropic_api_key=SecretStr(KEY), **extra)


@pytest.fixture(autouse=True)
def log_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "logs" / "sdk.jsonl"
    monkeypatch.setattr(triage_agent, "LOG_PATH", path)
    # note: a phase without approved sessions has a limit of 0
    six = metering.LIVE_BUDGET.model_copy(update={"subscription_requests": 6})
    monkeypatch.setattr(metering, "LIVE_BUDGET", six)
    return path


def rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def new_log(settings: Settings | None = None) -> RunLog:
    return RunLog(EVENTS["EV-0001"], settings or Settings())


def post_tool_use(response: Any, **extra: Any) -> Any:
    return {
        "hook_event_name": "PostToolUse",
        "tool_name": HISTORY,
        "tool_input": {"shipment_id": "SH-0001"},
        "tool_response": response,
        **extra,
    }


def test_the_prompt_is_the_same_as_in_build_1() -> None:
    assert SYSTEM_PROMPT == SYSTEM


@pytest.mark.parametrize("name", sorted(ALLOWED_TOOLS))
async def test_the_two_lookup_tools_are_allowed(name: str, log_path: Path) -> None:
    result = await new_log().can_use_tool(name, {}, ToolPermissionContext())
    assert isinstance(result, PermissionResultAllow)
    assert not log_path.exists()


@pytest.mark.parametrize(
    "name",
    [
        "Bash",
        "Write",
        "Edit",
        "Read",
        "WebFetch",
        "Agent",
        "mcp__shipdesk__notify_customer",
        "mcp__other__get_shipment_history",
        "get_shipment_history",
    ],
)
async def test_every_other_tool_is_denied_and_logged(name: str, log_path: Path) -> None:
    context = ToolPermissionContext(tool_use_id="toolu_1")
    result = await new_log().can_use_tool(name, {"command": "mail a@example.com"}, context)
    assert isinstance(result, PermissionResultDeny)
    assert name in result.message
    (row,) = rows(log_path)
    assert (row["tool"], row["outcome"], row["tool_use_id"]) == (name, "denied", "toolu_1")
    assert "a@example.com" not in log_path.read_text(encoding="utf-8")


def test_options_leave_no_way_around_the_callback() -> None:
    log = new_log()
    options = build_options(live(), log, max_turns=5)
    assert options.tools == []
    # note: an entry here would be approved before the callback is asked
    assert options.allowed_tools == []
    assert options.permission_mode == "default"
    assert options.can_use_tool == log.can_use_tool
    assert options.hooks is not None
    assert set(options.hooks) == {"PostToolUse", "PostToolUseFailure"}
    assert options.setting_sources == []
    assert options.skills == []
    assert options.strict_mcp_config
    assert options.verbatim_prompts
    assert options.max_turns == 5
    assert options.max_budget_usd == 0.25
    assert options.model == "claude-haiku-5-5"


@pytest.mark.parametrize("wrap", [lambda c: c, lambda c: {"content": c}, lambda c: c[0]["text"]])
async def test_the_hook_logs_a_redacted_result(wrap: Any, log_path: Path) -> None:
    shipment = call_tool("get_shipment_history", {"shipment_id": "SH-0001"})
    # note: no CUST- prefix, so only the key rule can catch it
    payload = {**shipment.model_dump(mode="json"), "customer_ref": "Jane Doe"}
    response = wrap([{"type": "text", "text": json.dumps(payload)}])
    assert (
        await new_log().on_tool_result(post_tool_use(response), "toolu_1", {"signal": None}) == {}
    )
    (row,) = rows(log_path)
    assert (row["outcome"], row["provider"], row["event_id"]) == ("ok", "anthropic", "EV-0001")
    assert row["input"] == {"shipment_id": "SH-0001"}
    raw = log_path.read_text(encoding="utf-8")
    assert "DEFRA" in raw
    assert "[REDACTED]" in raw
    assert "Jane Doe" not in raw


async def test_the_hook_marks_failed_calls(log_path: Path) -> None:
    error = call_tool("get_shipment_history", {"shipment_id": "SH-9999"})
    assert isinstance(error, ToolError)
    content = [{"type": "text", "text": error.model_dump_json()}]
    log = new_log()
    await log.on_tool_result(post_tool_use(content), "a", {"signal": None})
    failure: Any = {**post_tool_use(None), "hook_event_name": "PostToolUseFailure", "error": "boom"}
    await log.on_tool_result(failure, "b", {"signal": None})
    assert [r["outcome"] for r in rows(log_path)] == ["error", "error"]


async def test_sdk_tools_wrap_the_shared_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    assert [(t.name, t.input_schema) for t in SDK_TOOLS] == [
        (t["name"], t["input_schema"]) for t in TOOLS
    ]
    good = await SDK_TOOLS[0].handler({"shipment_id": "SH-0001"})
    assert good["is_error"] is False
    assert json.loads(good["content"][0]["text"])["shipment_id"] == "SH-0001"
    bad = await SDK_TOOLS[0].handler({"shipment_id": "SH-9999"})
    assert bad["is_error"] is True
    assert json.loads(bad["content"][0]["text"])["error"] == "shipment_not_found"

    def crash(name: str, tool_input: object) -> None:
        raise RuntimeError("secret path C:/internal")

    monkeypatch.setattr(triage_agent, "call_tool", crash)
    crashed = await SDK_TOOLS[0].handler({"shipment_id": "SH-0001"})
    assert crashed["is_error"] is True
    assert "secret" not in crashed["content"][0]["text"]


def test_subscription_never_passes_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "shell-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.invalid")
    assert Settings().sdk_auth == "subscription"
    assert build_options(live(), new_log()).env == {}
    with pytest.raises(RuntimeError), clean_auth_env():
        assert "ANTHROPIC_API_KEY" not in os.environ
        assert "ANTHROPIC_BASE_URL" not in os.environ
        raise RuntimeError
    assert os.environ["ANTHROPIC_API_KEY"] == "shell-key"


def test_api_key_mode_passes_the_key_from_settings() -> None:
    assert build_options(live(sdk_auth="api_key"), new_log()).env == {"ANTHROPIC_API_KEY": KEY}
    without = live(sdk_auth="api_key").model_copy(update={"anthropic_api_key": None})
    with pytest.raises(ValueError, match="SDK_AUTH=api_key"):
        build_options(without, new_log())


WHY = Purpose(run_name="test", run_reason="Checks what is logged for a session", case="EV-0001")


def init(source: str = "none", tools: list[str] | None = None) -> SystemMessage:
    names = sorted(ALLOWED_TOOLS) if tools is None else tools
    return SystemMessage(subtype="init", data={"tools": names, "apiKeySource": source})


def reply(message_id: str, *blocks: Any) -> AssistantMessage:
    return AssistantMessage(content=list(blocks), model="m", message_id=message_id)


def finished(**extra: Any) -> ResultMessage:
    fields: dict[str, Any] = {
        "subtype": "success",
        "duration_ms": 1,
        "duration_api_ms": 1,
        "is_error": False,
        "num_turns": 3,
        "session_id": "s",
        "stop_reason": "end_turn",
        "total_cost_usd": 0.001,
        "usage": {"input_tokens": 10, "output_tokens": 5},
        "result": "Looks like a holiday.",
        **extra,
    }
    return ResultMessage(**fields)


def fake_session(monkeypatch: pytest.MonkeyPatch, *messages: Any) -> list[bool]:
    key_visible: list[bool] = []

    async def query(**kwargs: Any) -> AsyncIterator[Any]:
        key_visible.append("ANTHROPIC_API_KEY" in os.environ)
        for message in messages:
            yield message
        raise RuntimeError("the sdk raises after an error result")

    monkeypatch.setattr(triage_agent, "query", query)
    return key_visible


async def test_a_finished_session_returns_the_answer(
    monkeypatch: pytest.MonkeyPatch, log_path: Path
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "shell-key")
    key_visible = fake_session(monkeypatch, init(), reply("a"), reply("a"), reply("b"), finished())
    answer = await run_agent(EVENTS["EV-0001"], settings=live(), purpose=WHY)
    assert answer == "Looks like a holiday."
    assert key_visible == [False]
    (row,) = rows(log_path)
    assert (row["kind"], row["auth"], row["model"]) == ("run", "subscription", "claude-haiku-5-5")
    assert (row["input_tokens"], row["output_tokens"], row["requests"]) == (10, 5, 2)


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ({"subtype": "error_max_turns", "is_error": True, "stop_reason": "tool_use"}, "max_turns"),
        ({"subtype": "error_max_budget_usd", "is_error": True}, "incomplete_response"),
        ({"stop_reason": "refusal"}, "incomplete_response"),
        ({"stop_reason": "max_tokens"}, "incomplete_response"),
        ({"stop_reason": "something_new"}, "incomplete_response"),
        ({"result": "  "}, "incomplete_response"),
    ],
)
async def test_no_usable_answer_goes_to_a_human(
    extra: dict[str, Any], reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_session(monkeypatch, init(), reply("a"), finished(**extra))
    result = await run_agent(EVENTS["EV-0001"], settings=live(), purpose=WHY)
    assert isinstance(result, NeedsHumanReview)
    assert (result.reason, result.turns) == (reason, 1)


async def test_a_call_the_cli_refuses_is_still_logged_once(
    monkeypatch: pytest.MonkeyPatch, log_path: Path
) -> None:
    calls = [
        ToolUseBlock(id="a", name="Bash", input={}),
        ToolUseBlock(id="b", name=HISTORY, input={}),
    ]
    fake_session(monkeypatch, init(), reply("m", *calls), reply("m", *calls), finished())
    await run_agent(EVENTS["EV-0001"], settings=live(), purpose=WHY)
    denied = [r["tool"] for r in rows(log_path) if r.get("outcome") == "denied"]
    assert denied == ["Bash"]


@pytest.mark.parametrize(
    ("messages", "error"),
    [
        ([init(source="ANTHROPIC_API_KEY")], "SDK_AUTH=subscription"),
        ([init(source="/login managed key")], "SDK_AUTH=subscription"),
        ([init(tools=[*ALLOWED_TOOLS, "Bash"])], "unexpected tools in the session: Bash"),
        ([init(), finished(is_error=True, result="Not logged in")], "Not logged in"),
    ],
)
async def test_a_wrong_session_stops_the_run(
    messages: list[Any], error: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_session(monkeypatch, *messages)
    with pytest.raises(AgentRunError, match=error):
        await run_agent(EVENTS["EV-0001"], settings=live(), purpose=WHY)


async def test_openrouter_is_rejected() -> None:
    with pytest.raises(ClaudeOnlyError, match="Agent SDK requires LLM_PROVIDER=anthropic"):
        await run_agent(EVENTS["EV-0001"], settings=live(llm_provider="openrouter"), purpose=WHY)


@pytest.mark.parametrize("script", load_mock_scripts(), ids=lambda s: s.case)
async def test_replay_reaches_the_scripted_answer(script: MockScript, log_path: Path) -> None:
    assert script.event_id is not None
    answer = await run_agent(EVENTS[script.event_id])
    assert isinstance(answer, str)
    assert TriageResult.model_validate_json(answer) == script.final
    logged = rows(log_path)
    assert [r["tool"] for r in logged] == [
        f"mcp__shipdesk__{c.name}" for turn in script.turns for c in turn.tool_calls
    ]
    assert all(r["mode"] == "mock" and r["model"] == "mock" for r in logged)
    assert "CUST-" not in log_path.read_text(encoding="utf-8")


async def test_replay_keeps_the_turn_budget() -> None:
    result = await run_agent(EVENTS["EV-0001"], max_turns=2)
    assert result == NeedsHumanReview(reason="max_turns", turns=2, stop_reason="tool_use")


def test_cli_replays_in_mock_mode(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--shipment", "SH-0001"]) == 0
    captured = capsys.readouterr()
    assert TriageResult.model_validate_json(captured.out).shipment_id == "SH-0001"
    assert "offline replay" in captured.err


def test_cli_names_the_auth_method_but_not_the_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LLM_MODE", "live")
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("SDK_AUTH", "api_key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    fake_session(monkeypatch, init(source="ANTHROPIC_API_KEY"), finished())
    why = ["--reason", "Checks what the command line prints"]
    assert main(["--shipment", "SH-0001", *why]) == 0
    captured = capsys.readouterr()
    assert "Agent SDK auth: api_key" in captured.err
    assert KEY not in captured.err + captured.out


@pytest.mark.parametrize("args", [["SH-0777"], ["SH-0001", "--max-turns", "0"]])
def test_cli_rejects_bad_arguments(args: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--shipment", *args])
    assert exc.value.code == 2


def live_log() -> list[CallRecord]:
    lines = metering.LIVE_LOG.read_text(encoding="utf-8").splitlines()
    return [CallRecord.model_validate_json(line) for line in lines]


async def test_a_session_logs_every_request_with_a_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_session(monkeypatch, init(), reply("a"), reply("a"), reply("b"), finished())
    await run_agent(EVENTS["EV-0001"], settings=live(), purpose=WHY)
    first, last = live_log()
    assert (first.login, first.turn, last.turn) == ("subscription", 1, 2)
    assert (first.reason, last.reason) == WHY.reasons
    # note: the sdk only gives a total, so no request gets a number that isn't its own
    assert (first.tokens_recorded, first.session) == (False, None)
    assert last.session and (last.session.requests, last.session.output_tokens) == (2, 5)


async def test_a_session_that_breaks_still_logs_its_replies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_session(monkeypatch, init(), reply("a"))
    with pytest.raises(RuntimeError):
        await run_agent(EVENTS["EV-0001"], settings=live(), purpose=WHY)
    assert [(r.result, r.session) for r in live_log()] == [("ok", None)]


async def test_no_session_without_a_purpose(monkeypatch: pytest.MonkeyPatch) -> None:
    started = fake_session(monkeypatch, init(), finished())
    with pytest.raises(MissingReason):
        await run_agent(EVENTS["EV-0001"], settings=live())
    assert started == []


async def test_a_session_gets_no_more_turns_than_the_limit_has_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turns: list[int | None] = []

    async def query(**kwargs: Any) -> AsyncIterator[Any]:
        turns.append(kwargs["options"].max_turns)
        for message in (init(), reply("a"), reply("b"), finished()):
            yield message

    monkeypatch.setattr(triage_agent, "query", query)
    for _ in range(3):
        await run_agent(EVENTS["EV-0001"], settings=live(), purpose=WHY)
    with pytest.raises(metering.BudgetExceeded):
        await run_agent(EVENTS["EV-0001"], settings=live(), purpose=WHY)
    assert turns == [6, 4, 2]
