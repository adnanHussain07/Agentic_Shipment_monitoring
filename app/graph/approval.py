"""The run stops here until a person decides, for minutes or for days."""

from typing import Literal

from langgraph.types import interrupt
from shipdesk_core.policy import EXECUTABLE, approval_required

from app.graph.state import ApprovalRequest, HumanDecision, TriageState


def human_approval_node(state: TriageState) -> TriageState:
    """Runs again from the top on resume, so nothing before interrupt() may have a side effect."""
    result = state["triage_result"]
    if result is None or not approval_required(result, tainted=state["tainted"]):
        return {"needs_human_approval": False, "human_decision": None}
    request = ApprovalRequest(
        shipment_id=result.shipment_id,
        action=result.recommended_action,
        tainted=state["tainted"],
        triage_result=result,
    )
    answer = interrupt(request.model_dump(mode="json"))
    return {
        "needs_human_approval": True,
        "human_decision": HumanDecision.model_validate(answer),
    }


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
