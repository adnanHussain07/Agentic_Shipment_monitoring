"""A mock client that keeps its requests, and short ways to build runs."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from anthropic.types import Message, TextBlock, ToolUseBlock, Usage
from shipdesk_core.fixtures import load_events
from shipdesk_core.llm import MockAnthropic, MockMessages, load_mock_scripts
from shipdesk_core.settings import Settings

from app.graph.checkpointer import Persistence, open_persistence
from app.graph.runner import TriageRunner
from app.tools.mcp_client import open_tools

EVENTS = load_events()
SCRIPTS = {script.case: script for script in load_mock_scripts()}
# note: the injection gate stops the other two before the model can answer
ANSWERED = {name: s for name, s in SCRIPTS.items() if not s.final.injection_suspected}


class RecordingMessages(MockMessages):
    def __init__(self) -> None:
        super().__init__(load_mock_scripts())
        self.requests: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Message:
        self.requests.append(kwargs | {"messages": list(kwargs["messages"])})
        return super().create(**kwargs)


class ScriptedMessages(MockMessages):
    """Plays fixed replies, for answers no fixture should contain. An exception is raised."""

    def __init__(self, *replies: Message | Exception) -> None:
        super().__init__([])
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Message:
        self.requests.append(kwargs | {"messages": list(kwargs["messages"])})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def client_with(messages: MockMessages) -> MockAnthropic:
    client = MockAnthropic()
    client.messages = messages
    return client


def reply(*blocks: TextBlock | ToolUseBlock, stop: Any = "tool_use") -> Message:
    return Message(
        id="msg_test",
        type="message",
        role="assistant",
        model="mock",
        content=list(blocks),
        stop_reason=stop,
        usage=Usage(input_tokens=1, output_tokens=1),
    )


def call(name: str, call_id: str = "a", **tool_input: Any) -> ToolUseBlock:
    return ToolUseBlock(type="tool_use", id=call_id, name=name, input=tool_input)


def lookup(shipment_id: str, call_id: str = "a") -> ToolUseBlock:
    return call("get_shipment_history", call_id, shipment_id=shipment_id)


def submit(case: str, call_id: str = "b", **changes: Any) -> ToolUseBlock:
    final = SCRIPTS[case].final.model_dump(mode="json")
    return call("submit_triage_result", call_id, **(final | changes))


@contextmanager
def open_runner(
    messages: MockMessages | None = None, settings: Settings | None = None
) -> Iterator[tuple[TriageRunner, Persistence]]:
    settings = settings or Settings()
    client = client_with(messages) if messages else MockAnthropic()
    with (
        open_persistence(settings) as persistence,
        open_tools(settings, persistence.store) as tools,
    ):
        yield TriageRunner(client, persistence, settings, tools), persistence
