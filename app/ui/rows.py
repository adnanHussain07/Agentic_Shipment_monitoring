"""Puts events, runs and closed cases into one list, what needs a person first."""

import datetime as dt
from typing import Final, Literal

from shipdesk_core.schemas import CarrierId, Contract

from app.api.desk import Cases
from app.graph.runner import RunView

Status = Literal["awaiting_approval", "failed", "unfinished", "waiting", "finished"]
# note: also the order on the screen
STATUS_NAMES: Final[dict[Status, str]] = {
    "awaiting_approval": "Waiting for approval",
    "failed": "Failed",
    "unfinished": "Not finished",
    "waiting": "Waiting for triage",
    "finished": "Closed",
}


class Row(Contract):
    status: Status
    name: str
    shipment_id: str | None
    carrier: CarrierId | None
    action: str | None = None
    # note: none if there is no run to open yet
    thread_id: str | None = None
    decision: str | None = None
    decided_by: str | None = None
    at: dt.datetime | None = None


def _run_name(thread_id: str) -> str:
    return thread_id.removeprefix("event-") if thread_id.startswith("event-") else thread_id[:8]


def _open_row(run: RunView) -> Row:
    finding = run.findings[0] if run.findings else None
    return Row(
        status=run.status,
        name=_run_name(run.thread_id),
        shipment_id=run.result.shipment_id if run.result else None,
        carrier=finding.carrier if finding else None,
        action=run.result.recommended_action if run.result else None,
        thread_id=run.thread_id,
        decision=run.decision.decision if run.decision else None,
        decided_by=run.decision.by if run.decision else None,
        at=run.decision.decided_at if run.decision else None,
    )


def rows_of(cases: Cases) -> list[Row]:
    opened = {run.thread_id: run for run in cases.open}
    rows = []
    for case in cases.not_triaged:
        thread_id = f"event-{case.event.event_id}"
        run = opened.get(thread_id)
        if run and case.status == "pending":
            # note: its run has started, that row says more
            continue
        # note: a failed event and its run are one problem, so one row
        opened.pop(thread_id, None)
        rows.append(
            Row(
                status="failed" if case.status == "failed" else "waiting",
                name=case.event.event_id,
                shipment_id=case.event.shipment_id,
                carrier=case.event.carrier,
                thread_id=thread_id if run else None,
                at=case.received_at,
            )
        )
    rows += [_open_row(run) for run in opened.values()]
    rows += [
        Row(
            status="finished",
            name=case.event_id,
            shipment_id=case.shipment_id,
            carrier=case.carrier,
            action=case.recommended_action,
            thread_id=case.thread_id,
            decision=case.human_decision,
            decided_by=case.decided_by,
            at=case.closed_at,
        )
        for case in cases.closed
    ]
    order = list(STATUS_NAMES)
    return sorted(rows, key=lambda row: order.index(row.status))
