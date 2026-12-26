"""The only place that acts. No model is involved, and no carrier or customer is contacted."""

import datetime as dt
from functools import partial
from typing import Final

from shipdesk_core.schemas import ExceptionType, ToolError
from shipdesk_core.tools import OutboxRecord, notify_customer

from app.graph.state import Execution, Node, TriageState
from app.storage import CaseStore, ClosedCase, OutboxItem, OutboxKind

# note: fixed text, so nothing a model or a carrier wrote can reach a customer
_REASONS: Final[dict[ExceptionType, str]] = {
    "customs_hold": "is being held at customs",
    "missed_scan": "is missing an expected tracking update",
    "cold_chain": "has a temperature alert that we are looking into",
    "carrier_delay": "is delayed",
    "other": "needs a closer look",
}


def customer_message(shipment_id: str, exception_type: ExceptionType) -> str:
    return (
        f"Your shipment {shipment_id} {_REASONS[exception_type]}. "
        "We are following it and will contact you when there is news."
    )


def make_executor(store: CaseStore) -> Node:
    def executor(state: TriageState) -> TriageState:
        result, thread_id = state["triage_result"], state["thread_id"]
        if result is None:
            raise ValueError("the executor needs a triage result")

        def queue(kind: OutboxKind, record: OutboxRecord) -> None:
            store.add_to_outbox(OutboxItem(thread_id=thread_id, kind=kind, **record.model_dump()))

        action = result.recommended_action
        if action == "notify_customer":
            text = customer_message(result.shipment_id, result.exception_type)
            receipt = notify_customer(
                result.shipment_id, text, write=partial(queue, "customer_message")
            )
            if isinstance(receipt, ToolError):
                done = Execution(action=action, status="failed", detail=receipt.message)
            else:
                done = Execution(action=action, status="queued", detail="message in the outbox")
        elif action == "recommend_reroute":
            text = f"Reroute approved for {result.shipment_id}. Stub: no carrier was contacted."
            now = dt.datetime.now(dt.UTC)
            record = OutboxRecord(shipment_id=result.shipment_id, queued_at=now, message=text)
            queue("reroute_stub", record)
            done = Execution(action=action, status="recorded_stub", detail=text)
        elif action == "escalate_carrier":
            done = Execution(
                action=action, status="recorded", detail="escalation noted on the case"
            )
        else:
            raise ValueError(f"{action} is not something to execute")
        return {"execution": done}

    return executor


def make_close_case(store: CaseStore) -> Node:
    def close_case(state: TriageState) -> TriageState:
        result = state["triage_result"]
        if result is None:
            raise ValueError("a case can't be closed without a triage result")
        store.close_case(
            ClosedCase(
                thread_id=state["thread_id"],
                event=state["event"],
                result=result,
                tainted=state["tainted"],
                decision=state["human_decision"],
                execution=state.get("execution"),
            )
        )
        return {}

    return close_case
