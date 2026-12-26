"""Run, resume and continue a triage from the terminal."""

import argparse
import getpass
import io
import json
import sys
from collections.abc import Sequence
from typing import get_args

from anthropic import APIError
from shipdesk_core.fixtures import load_events
from shipdesk_core.llm import get_client
from shipdesk_core.redaction import redact
from shipdesk_core.settings import Settings

from app.graph.checkpointer import DatabaseUnavailable, open_persistence
from app.graph.runner import RunRefused, RunView, TriageRunner
from app.graph.state import DecisionValue
from app.storage import ThreadBusy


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
    return parser


def _print(view: RunView) -> None:
    # note: the model never sees customer data, this is the second layer
    print(json.dumps(redact(view.model_dump(mode="json")), indent=2, ensure_ascii=False))
    print(f"thread_id: {view.thread_id}")
    if view.status == "awaiting_approval" and view.approval:
        print(
            f"Waiting for a decision on {view.approval.action}. Answer with:\n"
            f"  uv run python -m app.cli resume --thread {view.thread_id} --decision approved"
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    settings = Settings()
    if isinstance(sys.stdout, io.TextIOWrapper):
        # note: windows consoles may not be utf-8 and the model can return any character
        sys.stdout.reconfigure(encoding="utf-8")
    if settings.checkpointer_backend == "memory":
        print("CHECKPOINTER_BACKEND=memory: this run can't be resumed later.", file=sys.stderr)
    try:
        client = get_client(settings)
        with open_persistence(settings) as persistence:
            runner = TriageRunner(client, persistence, settings)
            if args.command == "run":
                events = load_events().values()
                event = next((e for e in events if e.shipment_id == args.shipment), None)
                if event is None:
                    parser.error(f"no sample event for shipment {args.shipment}")
                view = runner.start(event, args.thread)
            elif args.command == "resume":
                view = runner.resume(args.thread, args.decision, args.by or getpass.getuser())
            else:
                view = runner.carry_on(args.thread)
    except APIError as exc:
        print(f"Model request failed: {exc.message}", file=sys.stderr)
        return 1
    except (DatabaseUnavailable, RunRefused, ThreadBusy, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    _print(view)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
