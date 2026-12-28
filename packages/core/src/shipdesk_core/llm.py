"""One place that picks the live or mock model client."""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Final

import httpx2
from anthropic import Anthropic, AsyncAnthropic
from anthropic.types import Message, TextBlock, ToolUseBlock, Usage
from pydantic import Field, JsonValue

from shipdesk_core.metering import Meter, MissingReason
from shipdesk_core.paths import fixtures_dir
from shipdesk_core.providers import OPENROUTER_BASE_URL, OpenRouterMiddleware
from shipdesk_core.schemas import Contract, ShipmentId, TriageResult
from shipdesk_core.settings import Settings
from shipdesk_core.tools import DISPATCH

if TYPE_CHECKING:
    from anthropic._types import OpenTelemetryOptions

ANTHROPIC_BASE_URL = "https://api.anthropic.com"
# note: we have our own span for mock and live. the sdk would add a second one
# and send our trace id along
SDK_TRACING: "Final[OpenTelemetryOptions]" = {"propagation": False, "traces": False}
# note: retries count towards the free daily quota too, so keep this low
MAX_RETRIES = 2
# note: these answer a forced tool_choice with a 400, according to the api docs
NO_FORCED_TOOL = re.compile(r"claude-((opus|sonnet)-5-[56]|(fable|mythos)-5-[12])\b")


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


def _block_ids(message: Mapping[str, Any], block_type: str, id_field: str) -> list[str]:
    content = message["content"]
    if isinstance(content, str):
        return []
    blocks = (b if isinstance(b, Mapping) else b.model_dump() for b in content)
    return [b[id_field] for b in blocks if b["type"] == block_type]


def _check_tool_results(history: Sequence[Mapping[str, Any]]) -> None:
    """Fail like the real API does, so a broken loop can't pass in mock mode."""
    pending: list[str] = []
    for message in history:
        answered = _block_ids(message, "tool_result", "tool_use_id")
        if sorted(answered) != sorted(pending):
            raise ValueError(f"tool_result ids {answered} do not match tool_use ids {pending}")
        pending = _block_ids(message, "tool_use", "id") if message["role"] == "assistant" else []
    if pending:
        raise ValueError(f"tool_use ids {pending} have no tool_result")


def _answer_tool(choice: Mapping[str, Any], offered: Sequence[str]) -> str | None:
    """Name the tool that has to carry the final answer, if there is one."""
    if choice["type"] == "tool":
        if choice["name"] not in offered:
            raise ValueError(f"tool_choice names {choice['name']!r}, which is not in tools")
        return str(choice["name"])
    if choice["type"] == "any":
        # note: the final answer only fits a submit tool, never a lookup tool
        submit = next((name for name in offered if name not in DISPATCH), None)
        if submit is None:
            raise ValueError("tool_choice 'any' needs a submit tool once the script is done")
        return submit
    if choice["type"] == "auto":
        # note: with no submit tool on offer the answer is plain text
        return next((name for name in offered if name not in DISPATCH), None)
    return None


def _fake_tokens(payload: object) -> int:
    # note: about 4 chars per token, good enough for cost code to have something to add up
    return max(1, len(json.dumps(payload, default=str)) // 4)


def _error(kind: str, message: str) -> dict[str, JsonValue]:
    return {"type": "error", "error": {"type": kind, "message": message}}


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
            evidence=["No mock script covers this case."],
        ),
    )


class MockMessages:
    def __init__(self, scripts: Sequence[MockScript]) -> None:
        self._scripts = scripts

    def _pick(self, text: str) -> MockScript:
        event = re.search(r"\bEV-[0-9]{4}\b", text)
        shipment = re.search(r"\bSH-[0-9]{4}\b", text)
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
        _check_tool_results(history)
        tool_list = list(tools or [])
        script = self._pick(_first_user_text(history))
        turn = sum(1 for m in history if m["role"] == "assistant")
        call_id = f"{script.case}_{turn}"
        choice = tool_choice or {"type": "auto"}
        if choice["type"] in ("any", "tool") and NO_FORCED_TOOL.search(model):
            raise ValueError(f"tool_choice {choice['type']!r} is not supported by {model}")
        offered = [tool["name"] for tool in tool_list]
        step = script.turns[turn] if turn < len(script.turns) else None
        calls = [c for c in step.tool_calls if c.name in offered] if step else []

        content: list[TextBlock | ToolUseBlock] = []
        if step and calls and choice["type"] in ("auto", "any"):
            if step.text:
                content.append(TextBlock(text=step.text, type="text"))
            content.extend(
                ToolUseBlock(
                    id=f"toolu_mock_{call_id}_{i}",
                    name=call.name,
                    input=dict(call.input),
                    type="tool_use",
                )
                for i, call in enumerate(calls)
            )
        elif answer_tool := _answer_tool(choice, offered):
            content.append(
                ToolUseBlock(
                    id=f"toolu_mock_{call_id}_0",
                    name=answer_tool,
                    input=script.final.model_dump(mode="json"),
                    type="tool_use",
                )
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


def offline_client(mock: MockAnthropic | None = None) -> Anthropic:
    """A real client that never leaves the process, for libraries that refuse a stand-in."""
    messages = (mock or MockAnthropic()).messages

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.url.path != "/v1/messages":
            return httpx2.Response(404, json=_error("not_found_error", "only /v1/messages exists"))
        try:
            reply = messages.create(**json.loads(request.content))
        except ValueError as exc:
            return httpx2.Response(400, json=_error("invalid_request_error", str(exc)))
        return httpx2.Response(200, json=reply.model_dump(mode="json"))

    return Anthropic(
        api_key="offline",
        base_url=ANTHROPIC_BASE_URL,
        max_retries=0,
        open_telemetry=SDK_TRACING,
        http_client=httpx2.Client(transport=httpx2.MockTransport(answer)),
    )


class AsyncMockAnthropic:
    """Async twin of MockAnthropic."""

    def __init__(self, scripts: Sequence[MockScript] | None = None) -> None:
        self.messages = AsyncMockMessages(load_mock_scripts() if scripts is None else scripts)


def _live_options(settings: Settings, meter: Meter | None) -> dict[str, Any]:
    """Pass the key and URL explicitly, so a key never goes to the other provider."""
    if settings.llm_provider == "openrouter":
        name, key = "OPENROUTER_API_KEY", settings.openrouter_api_key
    else:
        name, key = "ANTHROPIC_API_KEY", settings.anthropic_api_key
    if key is None:
        raise ValueError(f"LLM_MODE=live needs {name}. Set it in .env or use mock mode.")
    if meter is None:
        raise MissingReason("a live client needs a meter with a reason, or nothing would be logged")
    if settings.llm_provider == "openrouter":
        return {
            "auth_token": key.get_secret_value(),
            "base_url": OPENROUTER_BASE_URL,
            "max_retries": MAX_RETRIES,
            # note: the meter is last, so it only counts what is really sent
            "middleware": [OpenRouterMiddleware(), meter],
            "open_telemetry": SDK_TRACING,
        }
    return {
        "api_key": key.get_secret_value(),
        "base_url": ANTHROPIC_BASE_URL,
        "max_retries": MAX_RETRIES,
        "middleware": [meter],
        "open_telemetry": SDK_TRACING,
    }


def get_client(
    settings: Settings | None = None, meter: Meter | None = None
) -> Anthropic | MockAnthropic:
    settings = settings or Settings()
    if settings.llm_mode == "mock":
        return MockAnthropic()
    return Anthropic(**_live_options(settings, meter))


def get_async_client(
    settings: Settings | None = None, meter: Meter | None = None
) -> AsyncAnthropic | AsyncMockAnthropic:
    settings = settings or Settings()
    if settings.llm_mode == "mock":
        return AsyncMockAnthropic()
    return AsyncAnthropic(**_live_options(settings, meter))
