"""What the graph needs from its tools, however they are reached."""

from typing import Protocol

from shipdesk_core.schemas import NotificationReceipt, NotifyCustomerInput, ToolError
from shipdesk_core.tools import ToolOutcome, call_tool

from app.storage import CaseStore
from app.tools.actions import queue_message


class ToolGateway(Protocol):
    def lookup(self, name: str, tool_input: object) -> ToolOutcome: ...
    def notify(self, request: NotifyCustomerInput) -> NotificationReceipt | ToolError: ...


class InProcessTools:
    """For tests and the memory backend, where another process couldn't see the store."""

    def __init__(self, store: CaseStore) -> None:
        self._store = store

    def lookup(self, name: str, tool_input: object) -> ToolOutcome:
        return call_tool(name, tool_input)

    def notify(self, request: NotifyCustomerInput) -> NotificationReceipt | ToolError:
        return queue_message(self._store, request)
