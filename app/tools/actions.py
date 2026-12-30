"""The two tools that write. Safe to repeat, because a client may retry after a lost answer."""

from functools import partial
from typing import TYPE_CHECKING

from shipdesk_core.fixtures import load_shipments
from shipdesk_core.schemas import (
    ExceptionEvent,
    IngestReceipt,
    NotificationReceipt,
    NotifyCustomerInput,
    ToolError,
)
from shipdesk_core.tools import OutboxRecord, invalid_argument, notify_customer

from app.security.approvals import check_recorded_approval
from app.storage import CaseStore, OutboxItem

if TYPE_CHECKING:
    from app.graph.checkpointer import Persistence


def _queue(store: CaseStore, thread_id: str, record: OutboxRecord) -> None:
    store.add_to_outbox(
        OutboxItem(thread_id=thread_id, kind="customer_message", **record.model_dump())
    )


def queue_message(
    persistence: "Persistence", request: NotifyCustomerInput
) -> NotificationReceipt | ToolError:
    if refused := check_recorded_approval(persistence, request):
        return refused
    store = persistence.store
    receipt = notify_customer(
        request.shipment_id, request.message, write=partial(_queue, store, request.request_id)
    )
    if isinstance(receipt, ToolError):
        return receipt
    # note: a repeat doesn't write, so answer with what is really in the outbox
    [queued] = [i for i in store.outbox(request.request_id) if i.kind == "customer_message"]
    if (queued.shipment_id, queued.message) != (request.shipment_id, request.message):
        return invalid_argument("This request_id was already used for another message.")
    return NotificationReceipt(shipment_id=queued.shipment_id, queued_at=queued.queued_at)


def refuse_event(event: ExceptionEvent) -> ToolError | None:
    """For every way in, whether the event is stored first or triaged right away."""
    # note: postgres can't store this character in json
    if "\x00" in (event.raw_payload.notes or ""):
        return invalid_argument("event.raw_payload.notes: null characters are not allowed")
    shipment = load_shipments().get(event.shipment_id)
    # note: the graph routes by the event's carrier, a wrong one would pick the wrong specialist
    if shipment and shipment.carrier != event.carrier:
        return invalid_argument(
            f"event.carrier: {event.carrier} is not the carrier of {event.shipment_id}"
        )
    return None


def ingest_event(store: CaseStore, event: ExceptionEvent) -> IngestReceipt | ToolError:
    if refused := refuse_event(event):
        return refused
    outcome = store.add_pending(event)
    if outcome == "conflict":
        return invalid_argument(
            f"{event.event_id} was already received with different content. "
            "Send a changed event under a new event_id."
        )
    return IngestReceipt(
        event_id=event.event_id,
        shipment_id=event.shipment_id,
        status="pending",
        already_received=outcome == "repeated",
        shipment_known=event.shipment_id in load_shipments(),
    )
