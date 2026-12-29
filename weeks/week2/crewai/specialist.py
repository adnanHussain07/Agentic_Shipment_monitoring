"""What the Crew and the Flow share: one specialist with core's prompt and tools."""

from collections.abc import Callable
from typing import Any

import quiet  # noqa: F401
from crewai import Agent
from crewai.tools import BaseTool
from llm import ROLES, CoreLLM
from pydantic import BaseModel, ConfigDict, Field
from shipdesk_core.answers import LookupCall, ReviewReason, check_answer, review_result
from shipdesk_core.policy import has_text, is_untrusted, keep_injection_flag
from shipdesk_core.schemas import (
    CarrierId,
    CheckCustomsCalendarInput,
    ExceptionEvent,
    GetShipmentHistoryInput,
    ToolError,
    TriageResult,
)
from shipdesk_core.specialists import SPECIALISTS
from shipdesk_core.strict import SUBMIT_TOOL
from shipdesk_core.tools import call_tool

# note: the same limit as the LangGraph loop
MAX_TURNS = 8
INPUTS: dict[str, type[BaseModel]] = {
    "get_shipment_history": GetShipmentHistoryInput,
    "check_customs_calendar": CheckCustomsCalendarInput,
}
# note: gives each agent its own metered client, named after its role
LLMFactory = Callable[[str], CoreLLM]


class Case(BaseModel):
    """What the tools saw during one run. The final checks need it, the agent doesn't."""

    event: ExceptionEvent
    lookups: list[LookupCall] = Field(default_factory=list)
    tainted: bool = False
    # note: a manager can ask more than one specialist, keep every answer
    submissions: list[TriageResult] = Field(default_factory=list)

    @classmethod
    def of(cls, event: ExceptionEvent) -> "Case":
        return cls(event=event, tainted=has_text(event.raw_payload.notes))

    @property
    def submitted(self) -> TriageResult | None:
        return self.submissions[-1] if self.submissions else None

    def conclude(self, submitted: object) -> tuple[TriageResult, ReviewReason | None]:
        outcome = (
            check_answer(self.event, submitted, self.lookups)
            if submitted is not None
            else ("no_tool_call", "the agent did not submit an answer")
        )
        if isinstance(outcome, TriageResult):
            return keep_injection_flag(outcome, self.submissions), None
        reason, detail = outcome
        result = review_result(self.event, reason, detail)
        return keep_injection_flag(result, self.submissions), reason


class LookupTool(BaseTool):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    case: Case = Field(exclude=True)

    def _run(self, **kwargs: Any) -> str:
        args = INPUTS[self.name].model_validate(kwargs).model_dump(mode="json")
        try:
            outcome = call_tool(self.name, args)
        except Exception:
            # note: the model gets no details, a stack trace could leak paths or data
            outcome = ToolError(
                error="upstream_unavailable", message=f"{self.name} failed.", retryable=True
            )
        self.case.tainted = self.case.tainted or is_untrusted(outcome)
        self.case.lookups.append(
            LookupCall(name=self.name, input=args, is_error=isinstance(outcome, ToolError))
        )
        return outcome.model_dump_json()


class SubmitTool(BaseTool):
    case: Case = Field(exclude=True)

    def _run(self, **kwargs: Any) -> str:
        result = TriageResult.model_validate(kwargs)
        self.case.submissions.append(result)
        return result.model_dump_json()


def make_specialist(carrier: CarrierId, case: Case, make: LLMFactory) -> Agent:
    knows = SPECIALISTS[carrier]
    tools: list[BaseTool] = [
        LookupTool(
            name=tool["name"],
            description=tool.get("description", ""),
            args_schema=INPUTS[tool["name"]],
            case=case,
        )
        for tool in knows.tools
    ]
    submit = SubmitTool(
        name=SUBMIT_TOOL["name"],
        description=SUBMIT_TOOL.get("description", ""),
        args_schema=TriageResult,
        result_as_answer=True,
        case=case,
    )
    return Agent(
        role=ROLES[carrier],
        goal="Triage the exception event you are given and submit one recommendation.",
        backstory=knows.system,
        tools=[*tools, submit],
        llm=make(ROLES[carrier]),
        allow_delegation=False,
        max_iter=MAX_TURNS,
        # note: the default repeats a failed task twice, requests included
        max_retry_limit=0,
        verbose=False,
    )
