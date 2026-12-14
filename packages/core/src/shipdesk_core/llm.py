"""One place that picks the live or mock model client."""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from typing import Any

from anthropic import Anthropic, AsyncAnthropic
from anthropic.types import Message, TextBlock, ToolUseBlock, Usage
from pydantic import Field, JsonValue

from shipdesk_core.paths import fixtures_dir
from shipdesk_core.schemas import Contract, ShipmentId, TriageResult
from shipdesk_core.settings import Settings


class MockToolCall(Contract):
    name: str
    input: dict[str, JsonValue]


class MockTurn(Contract):
    text: str | None = None
    tool_calls: list[MockToolCall] = Field(min_length=1)


class MockScript(Contract):
    case: str
    shipment_id: ShipmentId
    event_id: str | None = None
    turns: list[MockTurn]
    final: TriageResult


@lru_cache
def load_mock_scripts() -> tuple[MockScript, ...]:
    paths = sorted((fixtures_dir() / "mock_scripts").glob("*.json"))
    return tuple(MockScript.model_validate_json(p.read_bytes()) for p in paths)


def _first_user_text(messages: Sequence[Mapping[str, Any]]) -> str:
    content = next((m["content"] for m in messages if m["role"] == "user"), "")
    if isinstance(content, str):
        return content
    return " ".join(b.get("text", "") for b in content if isinstance(b, Mapping))


def _fake_tokens(payload: object) -> int:
    # note: about 4 chars per token, good enough for cost code to have something to add up
    return max(1, len(json.dumps(payload, default=str)) // 4)


def _unknown_case(shipment_id: str) -> MockScript:
    return MockScript(
        case="unknown",
        shipment_id=shipment_id,
        turns=[],
        final=TriageResult(
            shipment_id=shipment_id,
            exception_type="other",
            is_false_positive=False,
            confidence=0.0,
            recommended_action="needs_human_review",
            reasoning="No mock script covers this case.",
        ),
    )


class MockMessages:
    def __init__(self, scripts: Sequence[MockScript]) -> None:
        self._scripts = scripts

    def _pick(self, text: str) -> MockScript:
        event = re.search(r"\bEV-\d{4}\b", text)
        shipment = re.search(r"\bSH-\d{4}\b", text)
        if event:
            for script in self._scripts:
                if script.event_id == event.group():
                    return script
        if shipment:
            for script in self._scripts:
                if script.shipment_id == shipment.group():
                    return script
        return _unknown_case(shipment.group() if shipment else "SH-0000")

    def create(
        self,
        *,
        max_tokens: int,
        messages: Iterable[Mapping[str, Any]],
        model: str,
        tools: Iterable[Mapping[str, Any]] | None = None,
        tool_choice: Mapping[str, Any] | None = None,
        stream: bool = False,
        **other: object,
    ) -> Message:
        """Keep no state: the turn comes from the history, so parallel runs can't mix."""
        if stream:
            raise NotImplementedError("the mock client does not stream")
        history = list(messages)
        tool_list = list(tools or [])
        script = self._pick(_first_user_text(history))
        turn = sum(1 for m in history if m["role"] == "assistant")
        call_id = f"{script.case}_{turn}"

        content: list[TextBlock | ToolUseBlock] = []
        if tool_choice and tool_choice.get("type") == "tool":
            final_input = script.final.model_dump(mode="json")
            content.append(
                ToolUseBlock(
                    id=f"toolu_mock_{call_id}_0",
                    name=tool_choice["name"],
                    input=final_input,
                    type="tool_use",
                )
            )
        elif tool_list and turn < len(script.turns):
            step = script.turns[turn]
            if step.text:
                content.append(TextBlock(text=step.text, type="text"))
            content.extend(
                ToolUseBlock(
                    id=f"toolu_mock_{call_id}_{i}",
                    name=call.name,
                    input=dict(call.input),
                    type="tool_use",
                )
                for i, call in enumerate(step.tool_calls)
            )
        else:
            content.append(TextBlock(text=script.final.model_dump_json(), type="text"))

        return Message(
            id=f"msg_mock_{call_id}",
            content=list(content),
            model=model,
            role="assistant",
            stop_reason="tool_use" if content[-1].type == "tool_use" else "end_turn",
            type="message",
            usage=Usage(
                input_tokens=_fake_tokens([other.get("system"), tool_list, history]),
                output_tokens=_fake_tokens([b.model_dump() for b in content]),
                cache_creation_input_tokens=0,
                cache_read_input_tokens=0,
            ),
        )


class AsyncMockMessages:
    def __init__(self, scripts: Sequence[MockScript]) -> None:
        self._sync = MockMessages(scripts)

    async def create(self, **kwargs: Any) -> Message:
        return self._sync.create(**kwargs)


class MockAnthropic:
    """Stands in for the real client, so every build runs offline and for free."""

    def __init__(self, scripts: Sequence[MockScript] | None = None) -> None:
        self.messages = MockMessages(load_mock_scripts() if scripts is None else scripts)


class AsyncMockAnthropic:
    """Async twin of MockAnthropic."""

    def __init__(self, scripts: Sequence[MockScript] | None = None) -> None:
        self.messages = AsyncMockMessages(load_mock_scripts() if scripts is None else scripts)


def _api_key(settings: Settings) -> str:
    if settings.anthropic_api_key is None:
        raise ValueError("LLM_MODE=live needs ANTHROPIC_API_KEY. Set it in .env or use mock mode.")
    return settings.anthropic_api_key.get_secret_value()


def get_client(settings: Settings | None = None) -> Anthropic | MockAnthropic:
    settings = settings or Settings()
    if settings.llm_mode == "mock":
        return MockAnthropic()
    return Anthropic(api_key=_api_key(settings))


def get_async_client(settings: Settings | None = None) -> AsyncAnthropic | AsyncMockAnthropic:
    settings = settings or Settings()
    if settings.llm_mode == "mock":
        return AsyncMockAnthropic()
    return AsyncAnthropic(api_key=_api_key(settings))
