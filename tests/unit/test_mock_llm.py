import inspect
from typing import Any

import pytest
from anthropic import Anthropic, AsyncAnthropic, BadRequestError, NotFoundError
from anthropic.resources.messages import Messages
from anthropic.types import TextBlock, ToolUseBlock
from pydantic import SecretStr
from shipdesk_core.llm import (
    AsyncMockAnthropic,
    MockAnthropic,
    MockMessages,
    MockScript,
    get_async_client,
    get_client,
    load_mock_scripts,
    offline_client,
)
from shipdesk_core.metering import Purpose, live_meter
from shipdesk_core.schemas import ToolError, TriageResult
from shipdesk_core.settings import Settings
from shipdesk_core.tools import TOOLS, call_tool

SCRIPTS = load_mock_scripts()
SUBMIT = {"name": "submit", "input_schema": {"type": "object"}}


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda s: s.case)
def test_a_labelled_false_positive_needs_no_intervention(script: MockScript) -> None:
    if script.final.is_false_positive:
        assert script.final.recommended_action == "no_action"


def ask(messages: list[dict[str, Any]], **kwargs: Any) -> Any:
    return MockAnthropic().messages.create(
        model="mock", max_tokens=1024, messages=messages, **kwargs
    )


def user(text: str) -> dict[str, Any]:
    return {"role": "user", "content": text}


def tool_results(*ids: str) -> dict[str, Any]:
    blocks = [{"type": "tool_result", "tool_use_id": i, "content": "{}"} for i in ids]
    return {"role": "user", "content": blocks}


def after_first_call() -> tuple[list[dict[str, Any]], str]:
    reply = ask([user("SH-0007")], tools=TOOLS)
    history = [user("SH-0007"), {"role": "assistant", "content": reply.content}]
    return history, reply.content[0].id


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda s: s.case)
def test_script_replays_to_its_final_answer(script: MockScript) -> None:
    messages = [user(f"Triage {script.event_id} for {script.shipment_id}")]
    seen_ids: set[str] = set()
    for turn in script.turns:
        reply = ask(messages, tools=TOOLS)
        assert reply.stop_reason == "tool_use"
        calls = [b for b in reply.content if isinstance(b, ToolUseBlock)]
        assert len(calls) == len(turn.tool_calls)
        for call in calls:
            assert call.id not in seen_ids
            seen_ids.add(call.id)
            outcome = call_tool(call.name, call.input)
            assert isinstance(outcome, ToolError) == (script.case == "shipment_not_found")
        messages.append({"role": "assistant", "content": reply.content})
        messages.append(tool_results(*(call.id for call in calls)))
    reply = ask(messages, tools=TOOLS)
    assert reply.stop_reason == "end_turn"
    assert isinstance(reply.content[0], TextBlock)
    assert TriageResult.model_validate_json(reply.content[0].text) == script.final


def test_scripts_cover_parallel_tool_calls() -> None:
    assert len(SCRIPTS) >= 6
    assert any(len(turn.tool_calls) > 1 for s in SCRIPTS for turn in s.turns)


def test_forced_tool_returns_the_final_answer_as_tool_input() -> None:
    reply = ask([user("SH-0007")], tools=[SUBMIT], tool_choice={"type": "tool", "name": "submit"})
    block = reply.content[0]
    assert isinstance(block, ToolUseBlock)
    assert block.name == "submit"
    assert TriageResult.model_validate(block.input).recommended_action == "recommend_reroute"


def test_bad_tool_results_are_rejected() -> None:
    history, call_id = after_first_call()
    for bad in (
        history,
        [*history, user("no results")],
        [*history, tool_results("wrong")],
        [*history, tool_results(call_id, "extra")],
        [tool_results("orphan")],
    ):
        with pytest.raises(ValueError, match="tool_"):
            ask(bad, tools=TOOLS)
    dumped = [history[0], {"role": "assistant", "content": [history[1]["content"][0].model_dump()]}]
    assert ask([*dumped, tool_results(call_id)], tools=TOOLS).stop_reason == "end_turn"


def test_tool_choice_and_offered_tools_are_respected() -> None:
    assert ask([user("SH-0007")], tools=TOOLS, tool_choice={"type": "none"}).stop_reason == (
        "end_turn"
    )
    with pytest.raises(ValueError, match="not in tools"):
        ask([user("SH-0007")], tools=TOOLS, tool_choice={"type": "tool", "name": "submit"})


def test_auto_answers_through_a_submit_tool_when_there_is_one() -> None:
    assert ask([user("SH-0007")], tools=[*TOOLS, SUBMIT]).content[0].name == "get_shipment_history"
    history, call_id = after_first_call()
    history.append(tool_results(call_id))
    assert ask(history, tools=[*TOOLS, SUBMIT]).content[0].name == "submit"
    assert ask(history, tools=TOOLS).stop_reason == "end_turn"


@pytest.mark.parametrize(
    ("model", "accepted"),
    [
        ("claude-haiku-5-5", True),
        ("claude-sonnet-5", True),
        ("claude-sonnet-5-5", False),
        ("claude-sonnet-5-6", False),
        ("claude-opus-5-6", False),
        ("claude-fable-5-2", False),
    ],
)
def test_forced_tool_choice_depends_on_the_model(model: str, accepted: bool) -> None:
    request: dict[str, Any] = {
        "model": model,
        "max_tokens": 1024,
        "messages": [user("SH-0007")],
        "tools": [SUBMIT],
    }
    for choice in ({"type": "any"}, {"type": "tool", "name": "submit"}):
        if accepted:
            reply = MockAnthropic().messages.create(**request, tool_choice=choice)
            assert reply.stop_reason == "tool_use"
        else:
            with pytest.raises(ValueError, match="not supported"):
                MockAnthropic().messages.create(**request, tool_choice=choice)
    assert MockAnthropic().messages.create(**request).stop_reason == "tool_use"


def test_offline_client_gives_the_same_reply_over_http() -> None:
    request: dict[str, Any] = {
        "model": "claude-haiku-5-5",
        "max_tokens": 1024,
        "messages": [user("SH-0002")],
        "tools": TOOLS,
    }
    client = offline_client()
    assert isinstance(client, Anthropic)
    assert client.messages.create(**request) == MockAnthropic().messages.create(**request)


def test_offline_client_turns_mock_errors_into_api_errors() -> None:
    client = offline_client()
    with pytest.raises(BadRequestError, match="not supported"):
        client.messages.create(
            model="claude-sonnet-5-6",
            max_tokens=1024,
            messages=[{"role": "user", "content": "SH-0007"}],
            tools=[{"name": "submit", "input_schema": {"type": "object"}}],
            tool_choice={"type": "any"},
        )
    with pytest.raises(NotFoundError):
        client.models.list()


def test_any_tool_choice_always_returns_a_tool_call() -> None:
    choice = {"type": "any"}
    first = ask([user("SH-0007")], tools=[*TOOLS, SUBMIT], tool_choice=choice)
    assert first.content[0].name == "get_shipment_history"
    history, call_id = after_first_call()
    history.append(tool_results(call_id))
    last = ask(history, tools=[*TOOLS, SUBMIT], tool_choice=choice)
    assert last.content[0].name == "submit"
    with pytest.raises(ValueError, match="submit tool"):
        ask(history, tools=TOOLS, tool_choice=choice)


def test_event_id_wins_over_shipment_id() -> None:
    reply = ask([user("EV-0007 mentions SH-0001")])
    assert TriageResult.model_validate_json(reply.content[0].text).shipment_id == "SH-0007"


def test_text_blocks_work_as_user_content() -> None:
    reply = ask([{"role": "user", "content": [{"type": "text", "text": "SH-0007"}]}])
    assert "recommend_reroute" in reply.content[0].text


@pytest.mark.parametrize("text", ["Triage SH-0777", "no ID at all"])
def test_unknown_case_asks_for_a_human(text: str) -> None:
    reply = ask([user(text)], tools=TOOLS)
    result = TriageResult.model_validate_json(reply.content[0].text)
    assert result.recommended_action == "needs_human_review"


def test_usage_is_reported() -> None:
    reply = ask([user("SH-0001")], tools=TOOLS)
    assert reply.usage.input_tokens > 0
    assert reply.usage.output_tokens > 0


async def test_async_client_gives_the_same_reply() -> None:
    request: dict[str, Any] = {
        "model": "mock",
        "max_tokens": 1024,
        "messages": [user("SH-0001")],
        "tools": TOOLS,
    }
    reply = await AsyncMockAnthropic().messages.create(**request)
    assert reply == MockAnthropic().messages.create(**request)


def test_mock_parameters_exist_on_the_real_client() -> None:
    real = inspect.signature(Messages.create).parameters
    named = {
        name
        for name, p in inspect.signature(MockMessages.create).parameters.items()
        if p.kind is not inspect.Parameter.VAR_KEYWORD
    }
    assert named <= set(real)


def test_factory_follows_llm_mode() -> None:
    assert isinstance(get_client(), MockAnthropic)
    live = Settings(llm_mode="live", anthropic_api_key=SecretStr("not-a-real-key"))
    why = Purpose(run_name="test", run_reason="Nothing here reaches a real model", case="EV-0001")
    meter = live_meter(live, why, run_id="r")
    assert isinstance(get_client(live, meter), Anthropic)
    assert isinstance(get_async_client(), AsyncMockAnthropic)
    assert isinstance(get_async_client(live, meter), AsyncAnthropic)


def test_live_mode_without_a_key_fails_early() -> None:
    settings = Settings(llm_mode="live").model_copy(update={"anthropic_api_key": None})
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        get_client(settings)
