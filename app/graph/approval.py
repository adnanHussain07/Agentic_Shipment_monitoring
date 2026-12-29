"""The run stops here until a person decides, for minutes or for days."""

from typing import Literal

from langgraph.errors import GraphInterrupt
from langgraph.types import interrupt
from shipdesk_core.policy import EXECUTABLE, approval_required

from app.graph.state import ApprovalRequest, HumanDecision, TriageState
from observability.instrumentation import step_span


def human_approval_node(state: TriageState) -> TriageState:
    """Runs again from the top on resume, so nothing before interrupt() may have a side effect."""
    result = state["triage_result"]
    # note: waiting is not an error. a run that waits has two of these spans, before and after
    with step_span("human_approval", expected=(GraphInterrupt,)) as span:
        if result is None or not approval_required(result, tainted=state["tainted"]):
            span.set_attribute("shipdesk.approval.status", "not_required")
            return {"needs_human_approval": False, "human_decision": None}
        request = ApprovalRequest(
            shipment_id=result.shipment_id,
            action=result.recommended_action,
            tainted=state["tainted"],
            triage_result=result,
        )
        span.set_attributes(
            {
                "shipdesk.approval.status": "waiting",
                "shipdesk.approval.action": result.recommended_action,
            }
        )
        decision = HumanDecision.model_validate(interrupt(request.model_dump(mode="json")))
        # note: not who decided, a name is personal data. it is on the case
        span.set_attribute("shipdesk.approval.status", decision.decision)
        return {"needs_human_approval": True, "human_decision": decision}


def after_approval(state: TriageState) -> Literal["executor", "close_case"]:
    result, decision = state["triage_result"], state["human_decision"]
    if result is None or result.recommended_action not in EXECUTABLE:
        return "close_case"
    # note: ask the policy again, a missing decision must never count as a yes
    if approval_required(result, tainted=state["tainted"]) and (
        decision is None or decision.decision != "approved"
    ):
        return "close_case"
    return "executor"
