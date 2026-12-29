"""Run either version on one shipment, or answer a paused Flow."""

import argparse
import contextlib
import getpass
import sys
from collections.abc import Sequence

from flow_version.triage_flow import Decision, resume_flow
from runs import run_case
from shipdesk_core.benchmark import open_ledger
from shipdesk_core.fixtures import load_events
from shipdesk_core.metering import BudgetExceeded, add_reason_option, checked_reason
from shipdesk_core.settings import Settings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", choices=["crew", "flow"], default="flow")
    parser.add_argument("--shipment", help="shipment ID, e.g. SH-0002")
    parser.add_argument("--resume", metavar="THREAD", help="answer a paused flow")
    parser.add_argument("--decision", choices=["approved", "rejected"])
    parser.add_argument("--by", default=getpass.getuser())
    add_reason_option(parser)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    try:
        if args.resume:
            if not args.decision:
                parser.error("--resume needs --decision")
            decision = Decision(decision=args.decision, by=args.by)
            with contextlib.redirect_stdout(sys.stderr):
                state = resume_flow(args.resume, decision)
            print(state.model_dump_json(indent=2))
            return 0
        event = next((e for e in load_events().values() if e.shipment_id == args.shipment), None)
        if event is None:
            parser.error(f"no sample event for shipment {args.shipment}")
        settings = Settings()
        reason = checked_reason(parser, args.reason, live=settings.llm_mode == "live")
        ledger = open_ledger(settings)
        # note: crewai draws boxes on stdout, keep that for the result
        with contextlib.redirect_stdout(sys.stderr):
            run = run_case(args.version, event, "smoke", settings, ledger, run_reason=reason)
    except (BudgetExceeded, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(run.model_dump_json(indent=2))
    if run.awaiting_approval and args.version == "flow":
        print(f"Waiting. uv run python main.py --resume {run.run_id} --decision approved")
    elif run.awaiting_approval:
        print("A person has to approve this. A Crew can't wait for that, so the run ends here.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
