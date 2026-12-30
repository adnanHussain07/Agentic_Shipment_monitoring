"""The screens: sign in, all runs, one run with its approval."""

import json
import os
from typing import Final, get_args

import streamlit as st
from shipdesk_core.schemas import CarrierId

from app.api.desk import LIST_LIMIT
from app.api.main import Me
from app.graph.runner import Progress, RunView
from app.graph.state import DecisionValue
from app.ui.client import ApiProblem, Conflict, DeskClient, NotAllowed, NotFound, SignedOut
from app.ui.reports import costs_screen, evals_screen
from app.ui.rows import STATUS_NAMES, Row, rows_of

API_URL: Final = os.environ.get("SHIPDESK_API_URL", "http://127.0.0.1:8000")
CARRIERS: Final[dict[str, str]] = {
    "dhl": "DHL",
    "maersk": "Maersk",
    "regional_ground": "Regional ground",
}
ACTIONS: Final = {
    "no_action": "No action",
    "notify_customer": "Notify the customer",
    "escalate_carrier": "Escalate to the carrier",
    "recommend_reroute": "Reroute the shipment",
    "needs_human_review": "Needs a person",
}
EXCEPTIONS: Final = {
    "customs_hold": "Customs hold",
    "missed_scan": "Missed scan",
    "cold_chain": "Cold chain",
    "carrier_delay": "Carrier delay",
    "other": "Other",
}
STEPS: Final = {
    "pre_classify": "The event was checked and sent to its carrier's specialist.",
    "model": "The model answered.",
    "human_approval": "Our code decided whether a person has to approve.",
    "executor": "The action was carried out.",
    "close_case": "The case was closed.",
}
EVENTS: Final = {
    "PU": "picked up",
    "DE": "delay",
    "AR": "arrived",
    "DL": "delivered",
    "RT": "rerouted",
    "HE": "held at customs",
    "AD": "new arrival time",
    "XL": "late, no clear reason",
    "CC": "cold chain broken",
}
PAGES: Final = ("Runs", "Start a run", "Evals", "Costs")
OUTCOMES: Final = {
    "queued": "The message is queued.",
    "recorded": "The action is recorded on the case.",
    "recorded_stub": "The reroute is recorded. No carrier was contacted, this is a demo system.",
    "failed": "The action failed.",
}
WIDTHS: Final = (4, 4, 6, 7, 8, 7, 4)

# note: text from a model, a carrier or a person only ever goes through st.text. everything else
# reads markdown, and a planted link or picture would work there


def sign_out(message: str | None = None) -> None:
    if client := st.session_state.get("client"):
        client.close()
    st.session_state.clear()
    if message:
        st.session_state.message = message


def open_run(thread_id: str | None) -> None:
    st.session_state.thread_id = thread_id
    for key in ("asked", "notice"):
        st.session_state.pop(key, None)


def all_runs() -> None:
    open_run(None)
    st.session_state.page = PAGES[0]


def sign_in_screen() -> None:
    st.title("Shipment Desk")
    if message := st.session_state.pop("message", None):
        st.warning(message)
    with st.form("sign_in", width=480):
        token = st.text_input("API token", type="password", autocomplete="off")
        sent = st.form_submit_button("Sign in", type="primary")
    st.caption("You get a token from whoever runs the desk. Reloading the page signs you out.")
    if not sent:
        return
    if not token.strip():
        st.error("Enter your token.")
        return
    try:
        client = DeskClient(API_URL, token.strip())
        me = client.me()
    except ApiProblem as exc:
        st.error(str(exc))
        return
    st.session_state.client, st.session_state.me = client, me
    st.rerun()


def side_bar(me: Me) -> None:
    with st.sidebar:
        st.caption("Signed in as")
        st.text(me.name)
        st.caption(
            "You can approve and reject." if me.can_approve else "You can't approve or reject."
        )
        st.radio("Page", PAGES, key="page", on_change=open_run, args=(None,))
        st.button("Sign out", on_click=sign_out)


def _decision(row: Row) -> str:
    if row.decision:
        return f"{row.decision.capitalize()} by {row.decided_by}"
    return "Not needed" if row.status == "finished" else "-"


def _line(row: Row, number: int) -> None:
    columns = st.columns(WIDTHS, vertical_alignment="center")
    columns[0].text(row.name)
    columns[1].text(row.shipment_id or "-")
    columns[2].text(CARRIERS[row.carrier] if row.carrier else "-")
    columns[3].text(STATUS_NAMES[row.status])
    columns[4].text(ACTIONS[row.action] if row.action else "-")
    columns[5].text(_decision(row))
    if row.thread_id:
        key = f"open_{number}_{row.thread_id}"
        columns[6].button("Open", key=key, on_click=open_run, args=(row.thread_id,))


def runs_screen(client: DeskClient) -> None:
    head, refresh = st.columns([6, 1], vertical_alignment="bottom")
    head.title("Runs")
    refresh.button("Refresh")
    rows = rows_of(client.cases())
    waiting = sum(row.status == "awaiting_approval" for row in rows)
    st.caption(f"{waiting} waiting for approval" if waiting else "Nothing waits for approval.")
    left, right = st.columns(2)
    statuses = left.multiselect(
        "Status", list(STATUS_NAMES), format_func=STATUS_NAMES.__getitem__, placeholder="All"
    )
    carriers = right.multiselect(
        "Carrier", get_args(CarrierId), format_func=CARRIERS.__getitem__, placeholder="All"
    )
    shown = [
        row
        for row in rows
        if (not statuses or row.status in statuses) and (not carriers or row.carrier in carriers)
    ]
    if not shown:
        st.info("No runs match these filters." if rows else "There are no runs yet.")
        return
    titles = ("Event", "Shipment", "Carrier", "Status", "Recommendation", "Decision")
    for column, title in zip(st.columns(WIDTHS), titles, strict=False):
        column.caption(title)
    for number, row in enumerate(shown):
        _line(row, number)
    st.caption(f"At most {LIST_LIMIT} of each kind are listed.")


def start_screen(client: DeskClient) -> None:
    st.title("Start a run")
    samples = client.samples()
    if samples.mode != "mock":
        st.info("This API uses the real model. Samples are turned off here, they would cost money.")
        return
    st.caption("Triages a made-up event with scripted model answers. It costs nothing.")
    events = {event.event_id: event for event in samples.events}
    chosen = st.selectbox(
        "Sample event",
        events,
        format_func=lambda e: (
            f"{e}: {events[e].shipment_id}, {CARRIERS[events[e].carrier]}, "
            f"{EVENTS[events[e].event_code]}"
        ),
    )
    event = events[chosen]
    if event.raw_payload.notes:
        st.caption("The carrier wrote")
        st.text(event.raw_payload.notes)
    if not st.button("Start", type="primary"):
        return
    with st.status("The run is going on") as status:
        for news in client.start_sample(chosen):
            if isinstance(news, Progress):
                st.text(STEPS.get(news.step, "The specialist is done."))
                continue
            status.update(label="The run is done", state="complete")
            st.session_state.thread_id = news.thread_id
    st.rerun()


def _warnings(run: RunView) -> None:
    if run.result and run.result.injection_suspected:
        st.error(
            "A carrier note may have tried to give the system orders. Check the data yourself."
        )
    if run.tainted:
        st.warning("The model read text written by the carrier. It can be wrong or misleading.")
    for finding in run.findings:
        if finding.review_reason:
            st.warning("Our own checks stepped in, the model's answer wasn't used as it was.")
            st.text(f"Reason: {finding.review_reason}")


def _recommendation(run: RunView) -> None:
    result = run.result
    if result is None:
        st.info("There is no recommendation yet.")
        return
    left, middle, right = st.columns(3)
    # note: not st.metric, it cuts off long words, and this is what a person approves
    for column, name, value in (
        (left, "Recommendation", ACTIONS[result.recommended_action]),
        (middle, "Problem", EXCEPTIONS[result.exception_type]),
        (right, "Confidence of the model", f"{result.confidence:.0%}"),
    ):
        column.caption(name)
        column.markdown(f"#### {value}")
    if result.is_false_positive:
        st.caption("Seen as a false alarm.")
    if result.is_downstream_effect:
        st.caption("Seen as the result of an earlier reroute.")
    st.subheader("Why")
    st.text(result.reasoning)
    st.subheader("Evidence")
    for item in result.evidence:
        st.text(f"• {item}")
    with st.expander("What the model looked up"):
        for finding in run.findings:
            for call in finding.lookups:
                failed = " (failed)" if call.is_error else ""
                st.text(f"{call.name}{failed}: {json.dumps(call.input, ensure_ascii=False)}")


def _notes(run: RunView) -> None:
    stopped = any(f.review_reason == "injection_detected" for f in run.findings)
    if not (run.carrier_notes or run.tainted or stopped):
        return
    st.subheader("Carrier's note (unverified)")
    if stopped:
        st.caption("Held back, because a note may try to give orders.")
    elif not run.carrier_notes:
        st.caption("No note of this shipment was saved with this run.")
    for note in run.carrier_notes:
        # note: a box for each, so a note can't look like a part of the page
        with st.container(border=True):
            st.text(note)


def _decided(run: RunView) -> None:
    if run.decision is None:
        return
    st.subheader("Decision")
    when = run.decision.decided_at.strftime("%Y-%m-%d %H:%M %Z")
    st.text(f"{run.decision.decision.capitalize()} by {run.decision.by}, {when}")
    if run.execution:
        st.caption(OUTCOMES[run.execution.status])
    elif run.decision.decision == "rejected":
        st.caption("Nothing was carried out.")


def _decide(client: DeskClient, thread_id: str, decision: DecisionValue) -> None:
    st.session_state.pop("asked", None)
    try:
        client.decide(thread_id, decision)
        notice = ("success", "Your decision is saved.")
    except SignedOut as exc:
        sign_out(str(exc))
        return
    except NotAllowed as exc:
        notice = ("error", str(exc))
    except Conflict:
        notice = ("warning", "Someone else was faster, or the run changed. This is how it is now.")
    except ApiProblem as exc:
        # note: the answer got lost, maybe not the decision. the screen loads the run again
        notice = ("error", f"{exc} Check below if your decision was saved before you try again.")
    st.session_state.notice = notice


def _ask(decision: DecisionValue) -> None:
    st.session_state.asked = decision
    st.session_state.pop("notice", None)


def _approval(client: DeskClient, me: Me, run: RunView) -> None:
    if run.approval is None:
        return
    st.subheader("Your decision")
    action = ACTIONS[run.approval.action]
    if not me.can_approve:
        st.info("You can't approve or reject. This run waits for someone with that right.")
        return
    asked: DecisionValue | None = st.session_state.get("asked")
    with st.container(horizontal=True):
        if asked is None:
            st.button("Approve", type="primary", on_click=_ask, args=("approved",))
            st.button("Reject", on_click=_ask, args=("rejected",))
            return
    word = "Approve" if asked == "approved" else "Reject"
    st.warning(f"{word} “{action}” for {run.approval.shipment_id}? This can't be undone.")
    with st.container(horizontal=True):
        args = (client, run.thread_id, asked)
        st.button(f"Yes, {word.lower()}", type="primary", on_click=_decide, args=args)
        st.button("Cancel", on_click=lambda: st.session_state.pop("asked", None))


def run_screen(client: DeskClient, me: Me, thread_id: str) -> None:
    st.button("← All runs", on_click=all_runs)
    if notice := st.session_state.pop("notice", None):
        kind, text = notice
        {"success": st.success, "warning": st.warning, "error": st.error}[kind](text)
    run = client.run(thread_id)
    st.title(run.result.shipment_id if run.result else "Run")
    st.caption(STATUS_NAMES[run.status])
    if run.status == "unfinished":
        st.warning("This run stopped before it was done. Whoever runs the desk can continue it.")
    _warnings(run)
    _recommendation(run)
    _notes(run)
    _decided(run)
    _approval(client, me, run)
    with st.expander("IDs for support"):
        st.text(f"Run: {run.thread_id}\nTrace: {run.trace_id}")


def main() -> None:
    st.set_page_config(page_title="Shipment Desk", layout="wide")
    client: DeskClient | None = st.session_state.get("client")
    if client is None:
        sign_in_screen()
        return
    try:
        # note: asked every time, a right that was taken away has to be gone here too
        me = client.me()
        side_bar(me)
        if thread_id := st.session_state.get("thread_id"):
            run_screen(client, me, thread_id)
        elif st.session_state.page == "Start a run":
            start_screen(client)
        elif st.session_state.page == "Evals":
            evals_screen(client.evals())
        elif st.session_state.page == "Costs":
            costs_screen(client.costs())
        else:
            runs_screen(client)
    except SignedOut as exc:
        sign_out(str(exc))
        st.rerun()
    except NotFound:
        st.info("There is nothing to show here.")
    except ApiProblem as exc:
        st.error(str(exc))
        st.button("Try again")


if __name__ == "__main__":
    main()
