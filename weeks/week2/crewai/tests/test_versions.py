from typing import Any

import pytest
from conftest import Desk
from crew_version.crew import run_crew
from flow_version.triage_flow import is_waiting, start_flow
from llm import ROLES
from shipdesk_core.benchmark import CASES, find_problems, label
from shipdesk_core.fixtures import load_events
from shipdesk_core.metering import BudgetExceeded, Ledger
from shipdesk_core.providers import ClaudeOnlyError
from shipdesk_core.specialists import SPECIALISTS
from shipdesk_core.strict import SUBMIT_TOOL

EVENTS = load_events()
# note: the reroute, and the message on a run with a carrier note
NEEDS_APPROVAL = {"EV-0007", "EV-0014"}


def specialist_requests(desk: Desk) -> list[dict[str, Any]]:
    return [request for role, request in desk.requests if role in ROLES.values()]


def test_the_cases_cover_what_the_comparison_needs() -> None:
    assert {EVENTS[e].carrier for e in CASES} == {"dhl", "maersk", "regional_ground"}
    assert "recommend_reroute" in {label(e).recommended_action for e in CASES}
    assert {label(e).is_false_positive for e in CASES} == {True, False}


@pytest.mark.parametrize("event_id", CASES)
def test_the_crew_delegates_and_returns_the_answer(desk: Desk, event_id: str) -> None:
    done = run_crew(EVENTS[event_id], desk.make)
    assert find_problems(event_id, done.result) == []
    assert done.review_reason is None
    assert done.submitted == done.result
    assert desk.roles == ["Triage manager", ROLES[EVENTS[event_id].carrier]]
    assert done.awaiting_approval is (event_id in NEEDS_APPROVAL)


@pytest.mark.parametrize("event_id", CASES)
def test_the_flow_routes_in_code(desk: Desk, event_id: str) -> None:
    state = start_flow(EVENTS[event_id], "t1", desk.make, desk.db)
    assert find_problems(event_id, state.result) == []
    assert state.review_reason is None
    assert desk.roles == [ROLES[EVENTS[event_id].carrier]]
    assert is_waiting("t1", desk.db) is (event_id in NEEDS_APPROVAL)
    # note: nothing that needs approval may have run already
    assert (state.executed is None) is (
        event_id in NEEDS_APPROVAL or label(event_id).recommended_action == "no_action"
    )


def test_the_flow_takes_the_same_route_every_time(desk: Desk) -> None:
    for number in range(5):
        start_flow(EVENTS["EV-0002"], f"t{number}", desk.make, desk.db)
    assert desk.roles == [ROLES["maersk"]]


@pytest.mark.parametrize("version", ["crew", "flow"])
def test_specialists_get_the_prompt_and_tools_of_core(desk: Desk, version: str) -> None:
    event = EVENTS["EV-0014"]
    if version == "crew":
        run_crew(event, desk.make)
    else:
        start_flow(event, "t1", desk.make, desk.db)
    knows = SPECIALISTS["regional_ground"]
    for request in specialist_requests(desk):
        assert knows.system in request["system"][0]["text"]
        assert request["tools"] == [*knows.tools, SUBMIT_TOOL]
        assert request["max_tokens"] == 16_000
        assert not {"temperature", "tool_choice"} & set(request)
    assert "customer_ref" not in str(desk.requests)


def test_the_request_limit_stops_a_crew(desk: Desk) -> None:
    desk.ledger = Ledger(desk.db.with_name("small.jsonl"), max_requests=2, max_usd=1.0)
    with pytest.raises(BudgetExceeded):
        run_crew(EVENTS["EV-0002"], desk.make)
    assert len(desk.ledger.records) == 2


def test_crewai_needs_anthropic(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    with pytest.raises(ClaudeOnlyError):
        desk.make("x")
