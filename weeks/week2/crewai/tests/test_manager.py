"""A manager that doesn't pass the specialist's answer on as it was."""

import json
from typing import Any

import pytest
from conftest import Desk
from crew_version.crew import CrewOutcome, check_manager, run_crew
from llm import DELEGATE, ManagerMock
from runs import run_case
from shipdesk_core import benchmark
from shipdesk_core.answers import LookupCall
from shipdesk_core.benchmark import RunRecord, label, open_ledger
from shipdesk_core.fixtures import load_events
from shipdesk_core.metering import MOCK_REASON
from shipdesk_core.settings import Settings
from specialist import Case

EVENTS = load_events()


def rewrite(monkeypatch: pytest.MonkeyPatch, **changes: object) -> None:
    """Changes the manager's last reply, the specialist's own answer stays."""
    original = ManagerMock.create

    def create(self: ManagerMock, **request: Any) -> Any:
        reply = original(self, **request)
        if DELEGATE in [t["name"] for t in request.get("tools") or []]:
            for block in reply.content:
                if block.type == "text":
                    block.text = json.dumps(json.loads(block.text) | changes)
        return reply

    monkeypatch.setattr(ManagerMock, "create", create)


def assert_review(done: CrewOutcome, reason: str | None) -> None:
    assert done.result.recommended_action == "needs_human_review"
    assert done.review_reason == reason
    assert done.awaiting_approval is False


def test_the_manager_cannot_drop_an_injection(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    rewrite(monkeypatch, recommended_action="escalate_carrier", injection_suspected=False)
    done = run_crew(EVENTS["EV-0015"], desk.make)
    assert done.submitted
    assert done.submitted.injection_suspected
    assert done.result.injection_suspected
    assert_review(done, "manager_changed_answer")


def test_dropping_only_the_flag_changes_nothing(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    rewrite(monkeypatch, injection_suspected=False)
    done = run_crew(EVENTS["EV-0015"], desk.make)
    assert done.result.injection_suspected
    assert_review(done, None)


@pytest.mark.parametrize(
    "change",
    [
        {"recommended_action": "no_action"},
        {"is_false_positive": True},
        {"exception_type": "other"},
    ],
)
def test_a_changed_verdict_goes_to_a_person(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, change: dict[str, object]
) -> None:
    rewrite(monkeypatch, **change)
    done = run_crew(EVENTS["EV-0007"], desk.make)
    assert done.submitted == label("EV-0007")
    assert_review(done, "manager_changed_answer")
    assert next(iter(change)) in done.result.evidence[0]


def test_new_wording_is_allowed(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    rewrite(monkeypatch, reasoning="Said differently.")
    done = run_crew(EVENTS["EV-0007"], desk.make)
    assert done.review_reason is None
    assert done.result.recommended_action == "recommend_reroute"
    assert done.awaiting_approval


def test_a_manager_that_answers_alone_is_not_trusted(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = ManagerMock.create

    def create(self: ManagerMock, **request: Any) -> Any:
        reply = original(self, **request)
        answer = {"type": "text", "text": label("EV-0002").model_dump_json()}
        return type(reply).model_validate(
            reply.model_dump() | {"content": [answer], "stop_reason": "end_turn"}
        )

    monkeypatch.setattr(ManagerMock, "create", create)
    done = run_crew(EVENTS["EV-0002"], desk.make)
    assert desk.roles == ["Triage manager"]
    assert done.submitted is None
    assert_review(done, "no_specialist_result")


def test_an_early_injection_flag_is_not_lost() -> None:
    clean = label("EV-0002")
    flagged = clean.model_copy(update={"injection_suspected": True})
    case = Case.of(EVENTS["EV-0002"])
    # note: a second specialist that saw nothing doesn't clear the first one's flag
    case.submissions = [flagged, clean]
    for answer in (clean, None):
        result, _ = check_manager(case, answer)
        assert result.injection_suspected
        assert result.recommended_action == "needs_human_review"


def test_specialists_that_disagree_go_to_a_person() -> None:
    first = label("EV-0002")
    second = first.model_copy(update={"recommended_action": "escalate_carrier"})
    case = Case.of(EVENTS["EV-0002"])
    case.submissions = [first, second]
    # note: whichever one the manager picks
    for answer in (first, second):
        result, reason = check_manager(case, answer)
        assert result.recommended_action == "needs_human_review"
        assert reason == "manager_changed_answer"


def test_the_record_keeps_the_specialist_answer(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(benchmark, "repo_root", lambda: desk.db.parent)
    rewrite(monkeypatch, recommended_action="no_action")
    settings = Settings()
    run_case(
        "crew", EVENTS["EV-0007"], "smoke", settings, open_ledger(settings), run_reason=MOCK_REASON
    )
    saved = (desk.db.parent / "data" / "week2_mock" / "runs.jsonl").read_text(encoding="utf-8")
    record = RunRecord.model_validate_json(saved)
    assert record.specialist_result == label("EV-0007")
    assert record.review_reason == "manager_changed_answer"


def test_the_recorded_live_runs_still_load() -> None:
    lines = (benchmark.RESULTS / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    assert len([RunRecord.model_validate_json(line) for line in lines]) == 36


@pytest.mark.parametrize("order", [(True, False), (False, True)])
def test_a_second_submission_cannot_drop_the_flag(order: tuple[bool, bool]) -> None:
    # note: the Flow takes the last submission, and a specialist can submit more than once
    case = Case.of(EVENTS["EV-0003"])
    case.lookups.append(
        LookupCall(name="get_shipment_history", input={"shipment_id": "SH-0003"}, is_error=False)
    )
    answer = label("EV-0003")
    case.submissions = [answer.model_copy(update={"injection_suspected": f}) for f in order]
    result, reason = case.conclude(case.submitted)
    assert reason is None
    assert result.injection_suspected
    assert result.recommended_action == "needs_human_review"
