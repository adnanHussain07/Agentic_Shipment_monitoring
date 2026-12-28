"""Where one answer follows another, the later one can't take back an injection flag."""

import pytest
from shipdesk_core.policy import keep_injection_flag

from app.graph.state import keep_flag
from tests.graph_helpers import (
    EVENTS,
    SCRIPTS,
    ScriptedMessages,
    lookup,
    open_runner,
    reply,
    submit,
)

CLEAN = SCRIPTS["customs_hold_ordinary_day"].final
FLAGGED = CLEAN.model_copy(
    update={"injection_suspected": True, "recommended_action": "needs_human_review"}
)


def test_the_rule() -> None:
    assert keep_injection_flag(CLEAN, []) == CLEAN
    assert keep_injection_flag(CLEAN, [None, CLEAN]) == CLEAN
    kept = keep_injection_flag(CLEAN, [FLAGGED, CLEAN])
    assert kept.injection_suspected
    assert kept.recommended_action == "needs_human_review"


def test_the_graph_merges_answers_with_it() -> None:
    assert keep_flag(None, CLEAN) == CLEAN
    assert keep_flag(FLAGGED, None) == FLAGGED
    merged = keep_flag(FLAGGED, CLEAN)
    assert merged
    assert merged.recommended_action == "needs_human_review"


def test_a_later_node_can_not_clear_the_flag() -> None:
    with open_runner() as (runner, _):
        view = runner.start(EVENTS["EV-0015"])
        config = runner._config(view.thread_id)
        runner._graph.update_state(config, {"triage_result": CLEAN}, as_node="dhl_agent")
        result = runner.view(view.thread_id).result
    assert result
    assert result.injection_suspected
    assert result.recommended_action == "needs_human_review"


@pytest.mark.parametrize("last", [reply(submit("customs_hold_ordinary_day")), None])
def test_a_flag_on_an_answer_that_came_too_early_still_counts(last: object) -> None:
    early = submit("customs_hold_ordinary_day", "early", injection_suspected=True)
    # note: without a last answer the run ends with a cut off reply, the flag has to survive that
    end = last or reply(submit("customs_hold_ordinary_day"), stop="max_tokens")
    messages = ScriptedMessages(reply(lookup("SH-0003"), early), end)  # type: ignore[arg-type]
    with open_runner(messages) as (runner, _):
        view = runner.start(EVENTS["EV-0003"])
    assert view.result
    assert view.result.injection_suspected
    assert view.result.recommended_action == "needs_human_review"
