"""The autonomous version: a manager model decides who works on the event."""

import quiet  # noqa: F401
from crewai import Crew, CrewOutput, Process
from crewai.state.checkpoint_config import CheckpointConfig
from pydantic import BaseModel
from shipdesk_core.answers import ReviewReason
from shipdesk_core.policy import approval_required
from shipdesk_core.schemas import ExceptionEvent, TriageResult
from specialist import Case, LLMFactory

from crew_version.agents import manager, specialists
from crew_version.tasks import triage_task


class CrewOutcome(BaseModel):
    result: TriageResult
    review_reason: ReviewReason | None
    tainted: bool
    # note: a Crew has nothing to wait with. this only says that a person has to decide
    awaiting_approval: bool
    # note: what the specialist said, to see if the manager changed it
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


def run_crew(event: ExceptionEvent, make: LLMFactory) -> CrewOutcome:
    case = Case.of(event)
    output = build_crew(case, make).kickoff()
    answer = output.pydantic if isinstance(output, CrewOutput) else None
    result, reason = case.conclude(answer.model_dump(mode="json") if answer else None)
    return CrewOutcome(
        result=result,
        review_reason=reason,
        tainted=case.tainted,
        awaiting_approval=approval_required(result, tainted=case.tainted),
        submitted=TriageResult.model_validate(case.submitted) if case.submitted else None,
    )
