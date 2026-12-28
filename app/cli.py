"""Run, resume and continue a triage from the terminal."""

import argparse
import getpass
import io
import json
import sqlite3
import sys
import uuid
from collections.abc import Sequence
from typing import get_args

import psycopg
from anthropic import APIError
from shipdesk_core.fixtures import load_events
from shipdesk_core.llm import get_client
from shipdesk_core.metering import (
    BudgetExceeded,
    Purpose,
    add_reason_option,
    checked_reason,
    live_meter,
)
from shipdesk_core.redaction import redact
from shipdesk_core.settings import Settings

from app.graph.checkpointer import DatabaseUnavailable, open_persistence
from app.graph.executor import ActionUnavailable
from app.graph.runner import RunRefused, RunView, TriageRunner
from app.graph.state import DecisionValue
from app.storage import ThreadBusy
from app.tools.mcp_client import open_tools
from observability.otel_config import tracing


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Triage shipment exceptions with the graph.")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="triage the sample event of a shipment")
    run.add_argument("--shipment", required=True, help="shipment ID, e.g. SH-0007")
    run.add_argument("--thread", help="thread ID for the run, a new one by default")
    resume = commands.add_parser("resume", help="answer a run that waits for approval")
    resume.add_argument("--thread", required=True)
    resume.add_argument("--decision", required=True, choices=get_args(DecisionValue))
    resume.add_argument("--by", help="who decided, your user name by default")
    carry_on = commands.add_parser("continue", help="finish a run that was interrupted by a crash")
    carry_on.add_argument("--thread", required=True)
    for command in (run, resume, carry_on):
        add_reason_option(command)
    return parser


def _print(view: RunView) -> None:
    # note: the model never sees customer data, this is the second layer
    print(json.dumps(redact(view.model_dump(mode="json")), indent=2, ensure_ascii=False))
    print(f"thread_id: {view.thread_id}")
    print(f"trace_id: {view.trace_id}")
    if view.status == "awaiting_approval" and view.approval:
        print(
            f"Waiting for a decision on {view.approval.action}. Answer with:\n"
            f"  uv run python -m app.cli resume --thread {view.thread_id} --decision approved"
        )


def _fail(problem: str, settings: Settings, thread_id: str | None) -> int:
    print(problem, file=sys.stderr)
    # note: a memory run is gone when this process ends
    if thread_id and settings.checkpointer_backend != "memory":
        print(
            f"Continue with:\n  uv run python -m app.cli continue --thread {thread_id}",
            file=sys.stderr,
        )
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    settings = Settings()
    if isinstance(sys.stdout, io.TextIOWrapper):
        # note: windows consoles may not be utf-8 and the model can return any character
        sys.stdout.reconfigure(encoding="utf-8")
    if settings.checkpointer_backend == "memory":
        print("CHECKPOINTER_BACKEND=memory: this run can't be resumed later.", file=sys.stderr)
    # note: set once the run has started, before that there is nothing to continue
    active: str | None = None
    try:
        purpose = Purpose(
            run_name=f"cli {args.command}",
            run_reason=checked_reason(parser, args.reason, live=settings.llm_mode == "live"),
            case=args.shipment if args.command == "run" else f"thread {args.thread}",
        )
        client = get_client(settings, live_meter(settings, purpose, run_id=uuid.uuid4().hex))
        # note: outermost, so the spans of closing the tools are still sent
        with (
            tracing(settings),
            open_persistence(settings) as persistence,
            open_tools(settings, persistence.store) as tools,
        ):
            runner = TriageRunner(client, persistence, settings, tools)
            if args.command == "run":
                events = load_events().values()
                event = next((e for e in events if e.shipment_id == args.shipment), None)
                if event is None:
                    parser.error(f"no sample event for shipment {args.shipment}")
                active = args.thread or uuid.uuid4().hex
                # note: stderr, so stdout only holds the result
                print(f"Starting thread {active}", file=sys.stderr, flush=True)
                view = runner.start(event, active)
            elif args.command == "resume":
                active = args.thread
                view = runner.resume(args.thread, args.decision, args.by or getpass.getuser())
            else:
                active = args.thread
                view = runner.carry_on(args.thread)
    except APIError as exc:
        return _fail(f"Model request failed: {exc.message}", settings, active)
    except BudgetExceeded as exc:
        return _fail(f"Live limit reached: {exc}", settings, active)
    except ActionUnavailable as exc:
        return _fail(f"The action did not run: {exc}", settings, active)
    except (psycopg.Error, sqlite3.Error) as exc:
        return _fail(f"Database error: {type(exc).__name__}", settings, active)
    except (DatabaseUnavailable, RunRefused, ThreadBusy, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    _print(view)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
