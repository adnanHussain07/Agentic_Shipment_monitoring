"""Run the fixed cases on one version, one after another."""

import argparse
import contextlib
import sys
from collections.abc import Sequence
from typing import get_args

from runs import run_case
from shipdesk_core.benchmark import CASES, Phase, open_ledger
from shipdesk_core.fixtures import load_events
from shipdesk_core.metering import add_reason_option, checked_reason
from shipdesk_core.settings import Settings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", choices=["crew", "flow"], required=True)
    parser.add_argument("--phase", choices=get_args(Phase), default="first")
    parser.add_argument("--events", nargs="+", default=list(CASES))
    add_reason_option(parser)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    settings = Settings()
    reason = checked_reason(parser, args.reason, live=settings.llm_mode == "live")
    ledger = open_ledger(settings)
    for event_id in args.events:
        with contextlib.redirect_stdout(sys.stderr):
            event = load_events()[event_id]
            run = run_case(args.version, event, args.phase, settings, ledger, run_reason=reason)
        print(run.model_dump_json(), flush=True)
    print(f"{ledger.requests} requests, ${ledger.spent_usd} so far")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
