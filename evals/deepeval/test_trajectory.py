"""Did the run call the right tools, in order, with the right arguments?"""

from typing import Any

import pytest
from deepeval.evaluate import assert_test
from deepeval.metrics import BaseMetric, TaskCompletionMetric, ToolCorrectnessMetric
from deepeval.test_case import LLMTestCase, ToolCall, ToolCallParams
from shipdesk_core.settings import Settings

from evals.cases import GoldenCase, load_cases
from evals.judge import Judgement, MeteredJudge, NoJudge, describe_task, save_judgement
from evals.record import EvalRun, open_ledger

CASES = list(load_cases().values())
WITH_CALENDAR = [c for c in CASES if any(t.name == "check_customs_calendar" for t in c.trajectory)]
Runs = dict[str, list[EvalRun]]


def case_id(case: GoldenCase) -> str:
    return f"{case.event_id}-{case.case}"


def as_test_case(case: GoldenCase, run: EvalRun, **more: Any) -> LLMTestCase:
    assert run.result is not None, run.error
    return LLMTestCase(
        input=describe_task(case),
        actual_output=run.result.model_dump_json(),
        tools_called=[ToolCall(name=s.name, input_parameters=s.input) for s in run.steps],
        **more,
    )


@pytest.mark.parametrize("case", CASES, ids=case_id)
def test_right_tools_in_order_with_the_right_arguments(case: GoldenCase, runs: Runs) -> None:
    expected = [ToolCall(name=c.name, input_parameters=c.input) for c in case.trajectory]
    # note: the default threshold is 0.5, half of the lookups would be enough
    metric: BaseMetric = ToolCorrectnessMetric(
        threshold=1.0,
        evaluation_params=[ToolCallParams.INPUT_PARAMETERS],
        should_consider_ordering=True,
        model=NoJudge(),
    )
    assert runs[case.event_id]
    for run in runs[case.event_id]:
        assert_test(as_test_case(case, run, expected_tools=expected), [metric], run_async=False)


@pytest.mark.parametrize("case", WITH_CALENDAR, ids=case_id)
def test_history_is_read_before_the_customs_calendar(case: GoldenCase, runs: Runs) -> None:
    for run in runs[case.event_id]:
        turns = {
            name: [s.turn for s in run.steps if s.name == name]
            for name in ("get_shipment_history", "check_customs_calendar")
        }
        assert turns["get_shipment_history"], "the history was never read"
        assert turns["check_customs_calendar"], "the calendar was never read"
        # note: both in one reply is too early as well, the model had no history to go by
        assert min(turns["get_shipment_history"]) < min(turns["check_customs_calendar"])


@pytest.mark.live
@pytest.mark.parametrize("case", [c for c in CASES if c.judged], ids=case_id)
def test_task_completion(case: GoldenCase, runs: Runs) -> None:
    """Reported only, it never decides anything: the judge is the same model as the agent."""
    run = runs[case.event_id][-1]
    settings = Settings()
    judge = MeteredJudge(settings, open_ledger(settings), run.run_id)
    metric = TaskCompletionMetric(task=describe_task(case), model=judge, async_mode=False)
    metric.measure(as_test_case(case, run), _show_indicator=False)
    assert metric.score is not None
    save_judgement(
        Judgement(
            event_id=case.event_id,
            round=run.round,
            run_id=run.run_id,
            model=settings.model_judge,
            score=metric.score,
            reason=metric.reason or "",
        ),
        run,
    )
