"""One task. Who does it is the manager's decision."""

from crewai import Task
from shipdesk_core.schemas import ExceptionEvent, TriageResult
from shipdesk_core.specialists import event_prompt


def triage_task(event: ExceptionEvent) -> Task:
    return Task(
        description=(
            f"{event_prompt(event)}\n\n"
            "Delegate this to the specialist for the carrier in the event. Pass the complete "
            "event on word for word. Return the specialist's answer without changing it."
        ),
        expected_output="The specialist's TriageResult as JSON, and nothing else.",
        output_pydantic=TriageResult,
    )
