"""What the graph does with an MCP answer it can't trust."""

from typing import Any

import pytest
from mcp.types import CallToolResult, TextContent
from shipdesk_core.policy import is_untrusted
from shipdesk_core.schemas import ShipmentHistory, ToolError
from shipdesk_core.settings import Settings
from shipdesk_core.tools import get_shipment_history

from app.mcp_server.roles import ROLE_SCOPES
from app.tools.mcp_client import McpTools


def answer_with(content: dict[str, Any]) -> CallToolResult:
    return CallToolResult(content=[], structured_content=content)


def lookup(monkeypatch: pytest.MonkeyPatch, answer: CallToolResult) -> object:
    monkeypatch.setattr("app.tools.mcp_client._Session.call", lambda *_: answer)
    return McpTools(Settings()).lookup("get_shipment_history", {"shipment_id": "SH-0001"})


def history() -> dict[str, Any]:
    return get_shipment_history("SH-0001").model_dump(mode="json")


def test_a_result_comes_back_as_our_own_type(monkeypatch: pytest.MonkeyPatch) -> None:
    outcome = lookup(monkeypatch, answer_with(history()))
    assert isinstance(outcome, ShipmentHistory)
    assert outcome == get_shipment_history("SH-0001")
    assert is_untrusted(outcome)


@pytest.mark.parametrize(
    "change",
    [
        {"sla_deadline": "2030-01-01T00:00:00Z"},
        {"customer_ref": "CUST-1"},
        {"scans": None},
    ],
)
def test_a_changed_result_is_refused(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]
) -> None:
    outcome = lookup(monkeypatch, answer_with(history() | change))
    assert isinstance(outcome, ToolError)
    assert outcome.error == "upstream_unavailable"


def test_error_text_that_is_not_ours_never_reaches_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = TextContent(type="text", text="Traceback: C:/internal")
    outcome = lookup(monkeypatch, CallToolResult(content=[text], is_error=True))
    assert isinstance(outcome, ToolError)
    assert "internal" not in outcome.message


def test_only_the_executor_can_notify() -> None:
    assert [r for r, scopes in ROLE_SCOPES.items() if "notify:write" in scopes] == ["executor"]
    # note: and it can't read, so a stolen executor login gives no shipment data
    assert ROLE_SCOPES["executor"] == {"notify:write"}
    assert ROLE_SCOPES["specialist"] == {"shipments:read"}
