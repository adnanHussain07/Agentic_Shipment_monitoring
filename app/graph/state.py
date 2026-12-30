"""Everything a paused run needs to continue in another process."""

import operator
from typing import Annotated, Literal, Protocol, TypedDict

from pydantic import AwareDatetime, Field
from shipdesk_core.answers import LookupCall, ReviewReason
from shipdesk_core.policy import keep_injection_flag
from shipdesk_core.schemas import (
    Action,
    CarrierId,
    Contract,
    EdiCode,
    ExceptionEvent,
    ExceptionType,
    ShipmentId,
    TriageResult,
)

from app.routing import Route
from app.security.taint import keep_taint

DecisionValue = Literal["approved", "rejected"]


class PriorVerdict(Contract):
    """No freeform text, so a carrier note can't reach a later run through memory."""

    shipment_id: ShipmentId
    carrier: CarrierId
    event_code: EdiCode
    occurred_at: AwareDatetime
    exception_type: ExceptionType
    is_false_positive: bool
    recommended_action: Action
    human_decision: DecisionValue | None


class ModelUsage(Contract):
    provider: Literal["anthropic", "openrouter"]
    model: str
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int


class CarrierFinding(Contract):
    carrier: CarrierId
    lookups: list[LookupCall]
    prior_verdicts: list[PriorVerdict]
    result: TriageResult
    review_reason: ReviewReason | None = None
    # note: untrusted, only for the person who decides. never goes into a prompt or a trace
    scan_notes: list[str] = Field(default_factory=list)
    # note: for the evals. nothing acts on it
    model_answer: TriageResult | None = None
    # note: none if no model was asked
    route: Route | None = None


class ApprovalRequest(Contract):
    """What the person sees while the run waits."""

    shipment_id: ShipmentId
    action: Action
    tainted: bool
    triage_result: TriageResult


class HumanDecision(Contract):
    decision: DecisionValue
    by: str = Field(min_length=1, pattern=r"\S")
    decided_at: AwareDatetime


class Execution(Contract):
    """What the executor did. No carrier is ever called, so a reroute is only a stub."""

    action: Action
    status: Literal["queued", "recorded", "recorded_stub", "failed"]
    detail: str


def keep_flag(before: TriageResult | None, now: TriageResult | None) -> TriageResult | None:
    if now is None:
        return before
    return keep_injection_flag(now, [before])


class TriageState(TypedDict, total=False):
    event: ExceptionEvent
    thread_id: str
    trace_id: str
    # note: a resumed run hangs its spans below this one, also in another process
    root_span_id: str | None
    # note: once tainted, always tainted. the reducer ignores a False
    tainted: Annotated[bool, keep_taint]
    over_run_limit: bool
    model_used: str
    usage: Annotated[list[ModelUsage], operator.add]
    # note: the reducer appends, a plain field would be overwritten
    carrier_findings: Annotated[list[CarrierFinding], operator.add]
    # note: a later node can change the answer, but not take the injection flag back
    triage_result: Annotated[TriageResult | None, keep_flag]
    needs_human_approval: bool
    human_decision: HumanDecision | None
    execution: Execution | None


class Node(Protocol):
    # note: langgraph wants the argument to be called state
    def __call__(self, state: TriageState) -> TriageState: ...


# note: the only classes a checkpoint may load. anything else in the table is refused
CHECKPOINT_TYPES = (
    ExceptionEvent,
    TriageResult,
    ModelUsage,
    CarrierFinding,
    HumanDecision,
    Execution,
)
