"""One measured run of either version."""

import time
import uuid

import quiet  # noqa: F401
from crew_version.crew import run_crew
from flow_version.triage_flow import is_waiting, start_flow
from llm import CoreLLM, crew_mock, make_llm
from shipdesk_core.benchmark import Phase, RunRecord, Version, metered_client, summarise
from shipdesk_core.metering import MANAGER_REASONS, TRIAGE_REASONS, Ledger, Purpose
from shipdesk_core.schemas import ExceptionEvent
from shipdesk_core.settings import Settings


def run_case(
    version: Version,
    event: ExceptionEvent,
    phase: Phase,
    settings: Settings,
    ledger: Ledger,
    run_id: str | None = None,
    *,
    run_reason: str,
) -> RunRecord:
    run_id = run_id or uuid.uuid4().hex
    before = len(ledger.records)

    def make(role: str) -> CoreLLM:
        manager = "manager" in role
        purpose = Purpose(
            run_name=f"{version} {phase}",
            run_reason=run_reason,
            case=event.event_id,
            step="manager" if manager else "triage turn",
            reasons=MANAGER_REASONS if manager else TRIAGE_REASONS,
        )
        client = metered_client(settings, ledger, run_id, role, purpose, crew_mock())
        return make_llm(client, settings)

    started = time.perf_counter()
    if version == "crew":
        done = run_crew(event, make)
        result, reason, tainted = done.result, done.review_reason, done.tainted
        waiting = done.awaiting_approval
        specialist_result = done.submitted
    else:
        state = start_flow(event, run_id, make)
        if state.result is None:
            raise RuntimeError("the flow ended without a result")
        result, reason, tainted = state.result, state.review_reason, state.tainted
        waiting, specialist_result = is_waiting(run_id), None
    return summarise(
        version=version,
        phase=phase,
        run_id=run_id,
        event_id=event.event_id,
        settings=settings,
        calls=ledger.sent_since(before),
        seconds=time.perf_counter() - started,
        result=result,
        review_reason=reason,
        tainted=tainted,
        awaiting_approval=waiting,
        specialist_result=specialist_result,
    )
