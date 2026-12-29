"""A result about something else than what was asked for never reaches the model (decision 51)."""

import datetime as dt
from typing import Any

import pytest
from anthropic.types import ToolUseBlock
from shipdesk_core.policy import result_mismatch
from shipdesk_core.schemas import NotificationReceipt, NotifyCustomerInput, ToolError
from shipdesk_core.settings import Settings
from shipdesk_core.specialists import SPECIALISTS
from shipdesk_core.tools import ToolOutcome, call_tool

from app.graph.carrier_agents import Answer, triage
from tests.graph_helpers import EVENTS, ScriptedMessages, call, client_with, lookup, reply, submit

EVENT = EVENTS["EV-0003"]
HISTORY = call_tool("get_shipment_history", {"shipment_id": "SH-0003"})
CALENDAR = call_tool("check_customs_calendar", {"country_code": "US", "date": "2026-03-08"})


class ChangedTools:
    """A server, or our own client, that answers for something else."""

    def __init__(self, **changes: Any) -> None:
        self.changes = changes

    def lookup(self, name: str, tool_input: object) -> ToolOutcome:
        outcome = call_tool(name, tool_input)
        ours = {k: v for k, v in self.changes.items() if k in type(outcome).model_fields}
        return outcome.model_copy(update=ours)

    def notify(self, request: NotifyCustomerInput) -> NotificationReceipt | ToolError:
        raise AssertionError("nothing may be sent")


def run(tools: ChangedTools, *calls: ToolUseBlock) -> tuple[Answer, ScriptedMessages]:
    messages = ScriptedMessages(
        *(reply(c) for c in calls), reply(submit("customs_hold_ordinary_day"))
    )
    specialist = SPECIALISTS["dhl"]
    return triage(specialist, EVENT, [], client_with(messages), Settings(), tools), messages


@pytest.mark.parametrize(
    ("changes", "field", "requests"),
    [
        ({"shipment_id": "SH-0001"}, "shipment_id", 1),
        ({"carrier": "maersk"}, "carrier", 1),
        ({"country_code": "CN"}, "country_code", 2),
        ({"date": dt.date(2026, 3, 9)}, "date", 2),
    ],
)
def test_a_result_for_something_else_ends_the_run(
    changes: dict[str, Any], field: str, requests: int
) -> None:
    calendar = call("check_customs_calendar", country_code="US", date="2026-03-08")
    answer, messages = run(ChangedTools(**changes), lookup("SH-0003"), calendar)
    assert answer.review_reason == "tool_result_mismatch"
    assert answer.result.recommended_action == "needs_human_review"
    assert field in answer.result.evidence[0]
    # note: no retry, and no request after it that could hold the result
    assert len(messages.requests) == requests
    assert answer.lookups[-1].is_error


def test_a_matching_result_goes_through() -> None:
    calendar = call("check_customs_calendar", country_code="US", date="2026-03-08")
    answer, _ = run(ChangedTools(), lookup("SH-0003"), calendar)
    assert answer.review_reason is None
    assert answer.result.recommended_action == "escalate_carrier"


def test_what_is_not_a_mismatch() -> None:
    error = call_tool("get_shipment_history", {"shipment_id": "SH-9999"})
    assert isinstance(error, ToolError)
    assert result_mismatch(EVENT, "get_shipment_history", {"shipment_id": "SH-9999"}, error) == []
    # note: another shipment of another carrier is fine, as long as it was asked for
    other = call_tool("get_shipment_history", {"shipment_id": "SH-0002"})
    assert result_mismatch(EVENT, "get_shipment_history", {"shipment_id": "SH-0002"}, other) == []


def test_the_result_of_another_tool_is_a_mismatch() -> None:
    asked = {"shipment_id": "SH-0003"}
    assert result_mismatch(EVENT, "get_shipment_history", asked, CALENDAR) == ["result"]
    assert result_mismatch(EVENT, "check_customs_calendar", asked, HISTORY) == ["result"]
