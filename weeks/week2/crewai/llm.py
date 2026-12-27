"""CrewAI's own Anthropic provider on top of our client, so mock mode and the meter still work."""

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

import quiet  # noqa: F401
from anthropic import Anthropic
from anthropic.types import Message, TextBlock, ToolUseBlock, Usage
from crewai.llms.base_llm import BaseLLM
from crewai.llms.providers.anthropic.completion import AnthropicCompletion
from pydantic import Field
from shipdesk_core.llm import MockAnthropic, MockMessages, load_mock_scripts
from shipdesk_core.providers import require_anthropic
from shipdesk_core.schemas import CarrierId
from shipdesk_core.settings import Settings
from shipdesk_core.strict import SUBMIT_TOOL
from shipdesk_core.tools import TOOLS

ROLES: dict[CarrierId, str] = {
    "dhl": "DHL shipment specialist",
    "maersk": "Maersk shipment specialist",
    "regional_ground": "Regional ground shipment specialist",
}
MAX_TOKENS = 16_000
DELEGATE = "delegate_work_to_coworker"
CORE_TOOLS: dict[str, Any] = {tool["name"]: tool for tool in [*TOOLS, SUBMIT_TOOL]}


class CoreLLM(AnthropicCompletion):
    core_client: Any = Field(exclude=True, repr=False)

    def _build_sync_client(self) -> Any:
        return self.core_client

    def _build_async_client(self) -> Any:
        # note: crewai swallows this at start, so only a real async call fails
        raise ValueError("only the sync client is metered")

    def _convert_tools_for_interference(self, tools: Any) -> list[dict[str, Any]]:
        # note: crewai drops limits such as minItems, so send core's definitions like LangGraph
        converted = super()._convert_tools_for_interference(tools)
        return [CORE_TOOLS.get(tool["name"], tool) for tool in converted]

    def get_input_tokens_count(self, *args: Any, **kwargs: Any) -> int:
        # note: the provider would send an extra request for this
        return BaseLLM.get_input_tokens_count(self, *args, **kwargs)


def make_llm(client: Anthropic, settings: Settings) -> CoreLLM:
    # note: crewai marks our tools as strict, other providers ignore that without a word
    require_anthropic(settings, "Strict tool use")
    return CoreLLM(model=settings.model_for("strong"), max_tokens=MAX_TOKENS, core_client=client)


def _last_tool_result(messages: list[Mapping[str, Any]]) -> str:
    block = next(b for b in messages[-1]["content"] if b["type"] == "tool_result")
    content = block["content"]
    return content if isinstance(content, str) else str(content[0]["text"])


class ManagerMock(MockMessages):
    """Core has no script for a manager. This one delegates by carrier and passes the answer on."""

    def create(self, *, messages: Iterable[Mapping[str, Any]], **kwargs: Any) -> Message:
        history = list(messages)
        if DELEGATE not in [t["name"] for t in kwargs.get("tools") or []]:
            return super().create(messages=history, **kwargs)
        block: TextBlock | ToolUseBlock
        if len(history) == 1:
            text = json.dumps(history[0]["content"]).replace("\\", "")
            carrier = re.search(r'"carrier":\s*"(dhl|maersk|regional_ground)"', text)
            event = re.search(r"EV-\d{4}", text)
            if not carrier or not event:
                raise ValueError("the manager was not given the event")
            block = ToolUseBlock(
                type="tool_use",
                id="toolu_mock_manager",
                name=DELEGATE,
                input={
                    "task": f"Triage event {event.group()}",
                    "context": "",
                    "coworker": ROLES[carrier.group(1)],  # type: ignore[index]
                },
            )
        else:
            block = TextBlock(type="text", text=_last_tool_result(history))
        return Message(
            id="msg_mock_manager",
            type="message",
            role="assistant",
            model=str(kwargs["model"]),
            content=[block],
            stop_reason="tool_use" if block.type == "tool_use" else "end_turn",
            usage=Usage(input_tokens=1, output_tokens=1),
        )


def crew_mock() -> MockAnthropic:
    mock = MockAnthropic()
    mock.messages = ManagerMock(load_mock_scripts())
    return mock
