"""What the database says about a run. A token alone never sends a message."""

from typing import TYPE_CHECKING, Any

from shipdesk_core.policy import approval_required
from shipdesk_core.schemas import NotifyCustomerInput, ToolError, TriageResult

from app.graph.state import HumanDecision
from app.tools.messages import customer_message

if TYPE_CHECKING:
    # note: a type only, langgraph is slow to load
    from app.graph.checkpointer import Persistence


def _refused(why: str) -> ToolError:
    return ToolError(error="unauthorized", message=why, retryable=False)


def check_recorded_approval(
    persistence: "Persistence", request: NotifyCustomerInput
) -> ToolError | None:
    """Reads the saved run itself, so the caller's word for it doesn't count."""
    saved = persistence.checkpointer.get_tuple({"configurable": {"thread_id": request.request_id}})
    run: dict[str, Any] = saved.checkpoint["channel_values"] if saved else {}
    result, decision = run.get("triage_result"), run.get("human_decision")
    if (
        not isinstance(result, TriageResult)
        or result.recommended_action != "notify_customer"
        or result.shipment_id != request.shipment_id
    ):
        return _refused("No recorded run asks for this message.")
    # note: a run that doesn't say whether it is tainted counts as tainted
    if approval_required(result, tainted=run.get("tainted", True)) and not (
        isinstance(decision, HumanDecision) and decision.decision == "approved"
    ):
        return _refused("The recorded run has no approval for this message.")
    if request.message != customer_message(result.shipment_id, result.exception_type):
        return _refused("The text is not the one this run would send.")
    return None
