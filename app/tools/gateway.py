"""What the graph needs from its tools, however they are reached."""

from typing import TYPE_CHECKING, Protocol

from shipdesk_core.schemas import NotificationReceipt, NotifyCustomerInput, ToolError
from shipdesk_core.tools import ToolOutcome, call_tool

from app.tools.actions import queue_message

if TYPE_CHECKING:
    from app.graph.checkpointer import Persistence


class ToolGateway(Protocol):
    def lookup(self, name: str, tool_input: object) -> ToolOutcome: ...
    def notify(self, request: NotifyCustomerInput) -> NotificationReceipt | ToolError: ...


class InProcessTools:
    """For tests and the memory backend, where another process couldn't see the store."""

    def __init__(self, persistence: "Persistence") -> None:
        self._persistence = persistence

    def lookup(self, name: str, tool_input: object) -> ToolOutcome:
        return call_tool(name, tool_input)

    def notify(self, request: NotifyCustomerInput) -> NotificationReceipt | ToolError:
        return queue_message(self._persistence, request)
