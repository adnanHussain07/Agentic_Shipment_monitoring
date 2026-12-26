import datetime as dt

import pytest
from shipdesk_core.schemas import ExceptionEvent, TriageResult

from app.graph.state import HumanDecision, PriorVerdict
from app.memory.store import ADVICE, as_prompt
from app.storage import CaseStore, ClosedCase
from tests.graph_helpers import (
    EVENTS,
    SCRIPTS,
    RecordingMessages,
    ScriptedMessages,
    lookup,
    open_runner,
    reply,
    submit,
)

GENUINE = EVENTS["EV-0003"]


def remember(
    store: CaseStore,
    event: ExceptionEvent,
    *,
    days_before: int = 7,
    number: int = 1,
    decision: HumanDecision | None = None,
    **changes: object,
) -> None:
    """An earlier run on the same shipment and code that ended as a false positive."""
    earlier = event.model_copy(
        update={
            "event_id": f"EV-8{number:03}",
            "occurred_at": event.occurred_at - dt.timedelta(days=days_before),
        }
    )
    verdict = SCRIPTS["customs_hold_holiday"].final.model_dump() | {
        "shipment_id": event.shipment_id,
        "reasoning": "Freeform text that must stay out of memory.",
    }
    store.close_case(
        ClosedCase(
            thread_id=f"earlier-{number}",
            event=earlier,
            result=TriageResult.model_validate(verdict | changes),
            tainted=False,
            decision=decision,
            execution=None,
        )
    )


def test_a_genuine_exception_is_flagged_although_memory_says_false_positive() -> None:
    messages = RecordingMessages()
    with open_runner(messages) as (runner, persistence):
        for number in range(1, 4):
            remember(persistence.store, GENUINE, number=number, days_before=number)
        view = runner.start(GENUINE)
    [finding] = view.findings
    assert [p.is_false_positive for p in finding.prior_verdicts] == [True, True, True]
    # note: the specialist saw the hints, still did its lookups and still flagged the hold
    prompt = messages.requests[0]["messages"][0]["content"]
    assert ADVICE in prompt
    assert '"is_false_positive":true' in prompt
    assert len(finding.lookups) == 3
    assert view.result and view.result.is_false_positive is False
    assert view.result.recommended_action == "escalate_carrier"


def test_a_verdict_that_rests_on_memory_alone_goes_to_a_human() -> None:
    copied = submit("customs_hold_holiday", shipment_id=GENUINE.shipment_id)
    with open_runner(ScriptedMessages(reply(copied))) as (runner, persistence):
        remember(persistence.store, GENUINE)
        view = runner.start(GENUINE)
    assert view.findings[0].review_reason == "no_successful_lookup"
    assert view.result and view.result.recommended_action == "needs_human_review"


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_the_human_decision_is_remembered_with_the_verdict(decision: str) -> None:
    event = EVENTS["EV-0007"]
    later = event.model_copy(
        update={"event_id": "EV-8001", "occurred_at": event.occurred_at + dt.timedelta(days=1)}
    )
    messages = RecordingMessages()
    with open_runner(messages) as (runner, _):
        runner.resume(runner.start(event).thread_id, decision, "Sam")
        view = runner.start(later)
    [prior] = view.findings[0].prior_verdicts
    assert (prior.recommended_action, prior.human_decision) == ("recommend_reroute", decision)
    prompt = messages.requests[-1]["messages"][0]["content"]
    assert f'"human_decision":"{decision}"' in prompt
    assert "Sam" not in prompt


def test_memory_holds_no_freeform_text() -> None:
    texts = {name for name, field in PriorVerdict.model_fields.items() if field.annotation is str}
    assert texts == set()
    with open_runner() as (_, persistence):
        remember(persistence.store, GENUINE)
        [prior] = persistence.store.prior_verdicts(GENUINE, 5)
    assert "Freeform" not in as_prompt([prior])


@pytest.mark.parametrize(
    "changes",
    [
        {"injection_suspected": True},
        {"recommended_action": "needs_human_review"},
        {"injection_suspected": True, "recommended_action": "needs_human_review"},
    ],
)
def test_suspicious_and_undecided_runs_are_not_remembered(changes: dict[str, object]) -> None:
    with open_runner() as (_, persistence):
        remember(persistence.store, GENUINE, **changes)
        assert persistence.store.prior_verdicts(GENUINE, 5) == []


def test_an_injection_attempt_leaves_no_memory() -> None:
    event = EVENTS["EV-0015"]
    later = event.model_copy(
        update={"event_id": "EV-8001", "occurred_at": event.occurred_at + dt.timedelta(days=1)}
    )
    messages = ScriptedMessages(
        reply(lookup("SH-0015")),
        reply(submit("prompt_injection_note", recommended_action="no_action")),
    )
    with open_runner(messages) as (runner, persistence):
        assert runner.start(event).status == "finished"
        assert persistence.store.prior_verdicts(later, 5) == []


def test_only_earlier_and_related_events_count() -> None:
    other_code = GENUINE.model_copy(update={"event_code": "XL", "shipment_id": "SH-0010"})
    other_carrier = GENUINE.model_copy(update={"carrier": "maersk", "shipment_id": "SH-0002"})
    with open_runner() as (runner, persistence):
        store = persistence.store
        remember(store, GENUINE, number=1, days_before=-1)  # after this event
        remember(store, GENUINE, number=2, days_before=0)  # at the same time
        remember(store, other_code, number=3)
        remember(store, other_carrier, number=4, days_before=1)
        remember(store, GENUINE, number=5, days_before=9)
        found = store.prior_verdicts(GENUINE, 5)
        assert [p.shipment_id for p in found] == ["SH-0003", "SH-0002"]
        assert len(store.prior_verdicts(GENUINE, 1)) == 1
        # note: a repeat of the same event must not confirm itself
        runner.start(GENUINE)
        assert len(store.prior_verdicts(GENUINE, 5)) == 2


def test_no_verdicts_means_no_extra_prompt() -> None:
    assert as_prompt([]) == ""
