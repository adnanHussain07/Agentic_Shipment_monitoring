import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from anthropic.types import Message, TextBlock, ToolResultBlockParam, ToolUseBlock, Usage
from shipdesk_core.fixtures import load_events
from shipdesk_core.llm import MockAnthropic, MockMessages, MockScript, load_mock_scripts
from shipdesk_core.schemas import ToolError, TriageResult
from shipdesk_core.settings import Settings
from shipdesk_core.tools import TOOLS

from weeks.week1.raw_loop.python import agent
from weeks.week1.raw_loop.python.agent import (
    MAX_TOKENS,
    SYSTEM,
    NeedsHumanReview,
    check_tool_results,
    main,
    run_agent,
    run_tool,
)

EVENTS = load_events()
SCRIPTS = {script.case: script for script in load_mock_scripts()}


@pytest.fixture(autouse=True)
def log_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "logs" / "raw_loop.jsonl"
    monkeypatch.setattr(agent, "LOG_PATH", path)
    return path


class RecordingMessages(MockMessages):
    """Keeps every request, so tests can look at what the loop really sent."""

    def __init__(self, scripts: Sequence[MockScript]) -> None:
        super().__init__(scripts)
        self.requests: list[list[Any]] = []
        self.settings: list[dict[str, Any]] = []
        self.replies: list[Message] = []

    def create(self, **kwargs: Any) -> Message:
        self.requests.append(list(kwargs["messages"]))
        self.settings.append({k: v for k, v in kwargs.items() if k != "messages"})
        self.replies.append(super().create(**kwargs))
        return self.replies[-1]


class FixedMessages(MockMessages):
    def __init__(self, stop_reason: Any, text: str) -> None:
        super().__init__([])
        self._reply = Message(
            id="msg_fixed",
            type="message",
            role="assistant",
            model="mock",
            content=[TextBlock(type="text", text=text)],
            stop_reason=stop_reason,
            usage=Usage(input_tokens=1, output_tokens=1),
        )

    def create(self, **kwargs: Any) -> Message:
        return self._reply


def client_with(messages: MockMessages) -> MockAnthropic:
    client = MockAnthropic()
    client.messages = messages
    return client


def tool_call(call_id: str, shipment_id: str = "SH-0001", **extra: str) -> ToolUseBlock:
    return ToolUseBlock(
        id=call_id,
        name="get_shipment_history",
        input={"shipment_id": shipment_id, **extra},
        type="tool_use",
    )


def result_for(call_id: str) -> ToolResultBlockParam:
    return {"type": "tool_result", "tool_use_id": call_id, "content": "{}"}


def recording(*scripts: MockScript) -> tuple[RecordingMessages, MockAnthropic]:
    messages = RecordingMessages(scripts or list(SCRIPTS.values()))
    return messages, client_with(messages)


def endless_script(turns: int) -> MockScript:
    script = SCRIPTS["customs_hold_ordinary_day"]
    return script.model_copy(update={"turns": [script.turns[0]] * turns})


@pytest.mark.parametrize("script", SCRIPTS.values(), ids=lambda s: s.case)
def test_every_scripted_case_reaches_its_final_answer(script: MockScript) -> None:
    assert script.event_id is not None
    answer = run_agent(EVENTS[script.event_id])
    assert isinstance(answer, str)
    assert TriageResult.model_validate_json(answer) == script.final


def test_parallel_results_are_paired_with_their_calls() -> None:
    messages, client = recording()
    run_agent(EVENTS["EV-0002"], client=client)
    assistant, user = messages.requests[-1][-2:]
    calls = [b for b in assistant["content"] if isinstance(b, ToolUseBlock)]
    assert [call.input["country_code"] for call in calls] == ["CN", "NL"]
    assert [r["tool_use_id"] for r in user["content"]] == [call.id for call in calls]
    # note: the ids can match while the contents are swapped, so check both
    assert [json.loads(r["content"])["country_code"] for r in user["content"]] == ["CN", "NL"]


def test_the_observer_sees_every_call_with_its_result() -> None:
    seen: list[tuple[str, str]] = []
    run_agent(
        EVENTS["EV-0002"],
        on_tools=lambda calls, results: seen.extend(
            (c.id, r["tool_use_id"]) for c, r in zip(calls, results, strict=True)
        ),
    )
    assert len(seen) == 3
    assert all(call_id == result_id for call_id, result_id in seen)


def test_endless_tool_calls_stop_at_max_turns() -> None:
    messages, client = recording(endless_script(turns=50))
    result = run_agent(EVENTS["EV-0003"], max_turns=3, client=client)
    assert result == NeedsHumanReview(reason="max_turns", turns=3, stop_reason="tool_use")
    assert len(messages.requests) == 3


def test_an_answer_on_the_last_allowed_turn_still_counts() -> None:
    client = MockAnthropic([endless_script(turns=2)])
    assert isinstance(run_agent(EVENTS["EV-0003"], max_turns=3, client=client), str)


@pytest.mark.parametrize(
    "ids", [["b", "a"], ["a"], [], ["a", "b", "c"], ["a", "a"]], ids=lambda i: "-".join(i) or "none"
)
def test_bad_pairing_is_rejected(ids: list[str]) -> None:
    calls = [tool_call("a"), tool_call("b")]
    check_tool_results(calls, [result_for("a"), result_for("b")])
    with pytest.raises(ValueError, match="do not match"):
        check_tool_results(calls, [result_for(i) for i in ids])


@pytest.mark.parametrize(
    ("call", "code"),
    [
        (tool_call("a", "SH-9999"), "shipment_not_found"),
        (tool_call("a", unexpected="x"), "invalid_argument"),
        (tool_call("a").model_copy(update={"name": "notify_customer"}), "invalid_argument"),
    ],
)
def test_tool_errors_are_marked_for_the_model(call: ToolUseBlock, code: str) -> None:
    result = run_tool(call)
    assert result["is_error"] is True
    assert ToolError.model_validate_json(str(result["content"])).error == code


def test_a_crashing_tool_does_not_crash_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(name: str, tool_input: object) -> None:
        raise RuntimeError("secret path C:/internal")

    monkeypatch.setattr(agent, "call_tool", crash)
    messages, client = recording()
    assert isinstance(run_agent(EVENTS["EV-0001"], client=client), str)
    result = messages.requests[-1][-1]["content"][0]
    assert result["is_error"] is True
    assert ToolError.model_validate_json(result["content"]).error == "upstream_unavailable"
    assert "secret" not in result["content"]


@pytest.mark.parametrize(
    ("stop_reason", "text"),
    [("refusal", "No."), ("max_tokens", "The hold is"), ("end_turn", "  "), ("tool_use", "Hm.")],
)
def test_an_incomplete_response_goes_to_a_human(stop_reason: Any, text: str) -> None:
    client = client_with(FixedMessages(stop_reason, text))
    assert run_agent(EVENTS["EV-0001"], client=client) == NeedsHumanReview(
        reason="incomplete_response", turns=1, stop_reason=stop_reason
    )


def test_the_whole_assistant_turn_is_sent_back() -> None:
    script = SCRIPTS["customs_hold_holiday"]
    talking = script.model_copy(
        update={"turns": [t.model_copy(update={"text": "Checking."}) for t in script.turns]}
    )
    messages, client = recording(talking)
    run_agent(EVENTS["EV-0001"], client=client)
    for reply, request in zip(messages.replies, messages.requests[1:], strict=False):
        assistant = request[-2]
        assert assistant == {"role": "assistant", "content": reply.content}
        assert [b.type for b in assistant["content"]] == ["text", "tool_use"]


def test_each_request_carries_the_prompt_tools_and_limits() -> None:
    messages, client = recording()
    run_agent(EVENTS["EV-0002"], client=client)
    assert len(messages.settings) == 3
    for sent in messages.settings:
        assert sent["system"] == SYSTEM
        assert sent["tools"] == TOOLS
        assert sent["max_tokens"] == MAX_TOKENS
        assert sent["model"] == Settings().model_for("strong")


def test_a_pairing_bug_stops_the_run_before_the_next_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def wrong_id(call: ToolUseBlock) -> ToolResultBlockParam:
        return result_for("toolu_wrong")

    monkeypatch.setattr(agent, "run_tool", wrong_id)
    messages, client = recording()
    with pytest.raises(ValueError, match="toolu_wrong"):
        run_agent(EVENTS["EV-0001"], client=client)
    assert len(messages.requests) == 1


def test_every_turn_is_logged_without_message_text(log_path: Path) -> None:
    run_agent(EVENTS["EV-0002"])
    raw = log_path.read_text(encoding="utf-8")
    rows = [json.loads(line) for line in raw.splitlines()]
    assert [r["turn"] for r in rows] == [1, 2, 3]
    assert [r["stop_reason"] for r in rows] == ["tool_use", "tool_use", "end_turn"]
    assert [len(r["tools"]) for r in rows] == [1, 2, 0]
    assert all(r["role"] == "assistant" and r["mode"] == "mock" for r in rows)
    assert all(r["provider"] == "anthropic" and r["model"] for r in rows)
    assert all(r["input_tokens"] > 0 and r["output_tokens"] > 0 for r in rows)
    assert len({r["run_id"] for r in rows}) == 1
    assert "CUST-" not in raw
    assert "Lunar" not in raw


@pytest.mark.parametrize("shipment_id", ["SH-0001", "SH-0003"])
def test_cli_prints_the_final_answer(shipment_id: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--shipment", shipment_id]) == 0
    answer = TriageResult.model_validate_json(capsys.readouterr().out)
    assert answer.shipment_id == shipment_id


def test_cli_prints_the_human_review_result(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--shipment", "SH-0003", "--max-turns", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "needs_human_review"


@pytest.mark.parametrize("args", [["SH-0777"], ["SH-0001", "--max-turns", "0"]])
def test_cli_rejects_bad_arguments(args: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--shipment", *args])
    assert exc.value.code == 2


@pytest.mark.live
def test_live_run_gives_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MODE", "live")
    assert isinstance(run_agent(EVENTS["EV-0003"]), str)
