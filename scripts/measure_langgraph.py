"""The LangGraph side of the Week 2 comparison, on the same cases and the same request limit."""

import argparse
import time
import uuid
from collections.abc import Sequence
from typing import get_args

from shipdesk_core.benchmark import (
    CASES,
    Phase,
    RunRecord,
    metered_client,
    open_ledger,
    summarise,
)
from shipdesk_core.fixtures import load_events
from shipdesk_core.metering import Ledger, Purpose, add_reason_option, checked_reason
from shipdesk_core.settings import Settings

from app.graph.checkpointer import open_persistence
from app.graph.runner import TriageRunner
from app.tools.mcp_client import open_tools


def run_case(
    event_id: str, phase: Phase, settings: Settings, ledger: Ledger, reason: str
) -> RunRecord:
    run_id = uuid.uuid4().hex
    purpose = Purpose(run_name=f"langgraph {phase}", run_reason=reason, case=event_id)
    client = metered_client(settings, ledger, run_id, "specialist", purpose)
    before = len(ledger.records)
    # note: a fresh memory store per case. the crewai versions have no memory either
    with (
        open_persistence(settings) as persistence,
        open_tools(settings, persistence.store) as tools,
    ):
        runner = TriageRunner(client, persistence, settings, tools)
        started = time.perf_counter()
        view = runner.start(load_events()[event_id], run_id)
        seconds = time.perf_counter() - started
    return summarise(
        version="langgraph",
        phase=phase,
        run_id=run_id,
        event_id=event_id,
        settings=settings,
        calls=ledger.sent_since(before),
        seconds=seconds,
        result=view.result,
        review_reason=view.findings[0].review_reason,
        tainted=view.tainted,
        awaiting_approval=view.status == "awaiting_approval",
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=get_args(Phase), default="first")
    parser.add_argument("--events", nargs="+", default=list(CASES))
    add_reason_option(parser)
    args = parser.parse_args(argv)
    settings = Settings(checkpointer_backend="memory")
    reason = checked_reason(parser, args.reason, live=settings.llm_mode == "live")
    ledger = open_ledger(settings)
    for event_id in args.events:
        print(run_case(event_id, args.phase, settings, ledger, reason).model_dump_json())
    print(f"{ledger.requests} requests, ${ledger.spent_usd} so far")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
