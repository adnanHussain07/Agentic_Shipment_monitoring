"""The autonomous version: a manager model decides who works on the event."""

import quiet  # noqa: F401
from crewai import Crew, CrewOutput, Process
from crewai.state.checkpoint_config import CheckpointConfig
from pydantic import BaseModel
from shipdesk_core.answers import ReviewReason, review_result
from shipdesk_core.policy import apply_injection_gate, approval_required
from shipdesk_core.schemas import ExceptionEvent, TriageResult
from specialist import Case, LLMFactory

from crew_version.agents import manager, specialists
from crew_version.tasks import triage_task

# note: the manager may reword the reasoning, but not the verdict
VERDICT = ("exception_type", "is_false_positive", "recommended_action")


class CrewOutcome(BaseModel):
    result: TriageResult
    review_reason: ReviewReason | None
    tainted: bool
    # note: a Crew has nothing to wait with. this only says that a person has to decide
    awaiting_approval: bool
    # note: what the last specialist said, before the manager passed it on
    submitted: TriageResult | None


def build_crew(case: Case, make: LLMFactory, checkpoint: CheckpointConfig | None = None) -> Crew:
    return Crew(
        agents=specialists(case, make),
        tasks=[triage_task(case.event)],
        process=Process.hierarchical,
        manager_agent=manager(make),
        checkpoint=checkpoint,
        verbose=False,
    )


def check_manager(
    case: Case, answer: TriageResult | None
) -> tuple[TriageResult, ReviewReason | None]:
    """The manager is a model too, so its answer can't overrule what a specialist found."""
    result, reason = case.conclude(answer)
    changed = [
        f"{name} from {getattr(said, name)} to {getattr(answer, name)}"
        for said in case.submissions
        for name in VERDICT
        if answer and getattr(said, name) != getattr(answer, name)
    ]
    if not case.submissions:
        reason = "no_specialist_result"
        result = review_result(case.event, reason, "no specialist submitted an answer")
    elif changed:
        reason = "manager_changed_answer"
        result = review_result(case.event, reason, f"the manager changed {', '.join(changed)}")
    # note: last, because a review result starts without the flag
    if any(said.injection_suspected for said in [*case.submissions, *([answer] if answer else [])]):
        result = apply_injection_gate(result.model_copy(update={"injection_suspected": True}))
    return result, reason


def run_crew(event: ExceptionEvent, make: LLMFactory) -> CrewOutcome:
    case = Case.of(event)
    output = build_crew(case, make).kickoff()
    answer = output.pydantic if isinstance(output, CrewOutput) else None
    result, reason = check_manager(case, answer if isinstance(answer, TriageResult) else None)
    return CrewOutcome(
        result=result,
        review_reason=reason,
        tainted=case.tainted,
        awaiting_approval=approval_required(result, tainted=case.tainted),
        submitted=case.submitted,
    )
