"""Runs all eval layers and exits non-zero on any regression, so CI can block a merge."""

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from typing import Final, Literal, get_args

from shipdesk_core.metering import add_reason_option, checked_reason
from shipdesk_core.paths import repo_root

from evals.cases import CaseSet, selected_cases
from evals.record import load_runs, results_dir
from evals.report import as_text, build_report
from evals.tools import PROMPTFOO_DIR, ToolMissing, finish, promptfoo, start
from evals.validate_golden_cases import find_problems

# note: promptfoo uses 100 for a failed test, pytest uses 1. anything else means the tool broke
TEST_FAILED: Final = {"promptfoo": 100, "trajectory": 1}

# note: seconds. a live round took 4 minutes, these only stop a tool that hangs
LIMITS: Final = {"promptfoo": 1200, "judge": 900}
DEFAULT_LIMIT: Final = 180

Mode = Literal["mock", "live"]


def child_env(mode: Mode, round_no: int) -> dict[str, str]:
    return os.environ | {
        "LLM_MODE": mode,
        "LLM_PROVIDER": "anthropic",
        "PYTHONPATH": str(repo_root()),
        "PYTHONUTF8": "1",
        "EVAL_ROUND": str(round_no),
        "EVAL_USE_SAVED_RUNS": "1",
        "PROMPTFOO_PYTHON": sys.executable,
        "PROMPTFOO_CONFIG_DIR": str(repo_root() / "data" / "promptfoo"),
        # note: nothing leaves this machine except our own model requests
        "PROMPTFOO_DISABLE_TELEMETRY": "1",
        "PROMPTFOO_DISABLE_UPDATE": "1",
        "PROMPTFOO_DISABLE_SHARING": "1",
        "PROMPTFOO_DISABLE_REMOTE_GENERATION": "true",
        "PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION": "true",
        "TRACE_EXPORT": "none",
        "DEEPEVAL_TELEMETRY_OPT_OUT": "1",
        "DEEPEVAL_DISABLE_DOTENV": "1",
    }


def pytest(*args: str) -> list[str]:
    return [sys.executable, "-m", "pytest", "-q", *args]


def run_round(mode: Mode, round_no: int) -> dict[str, int]:
    env = child_env(mode, round_no)
    evaluation = promptfoo(
        "eval", "-c", "promptfooconfig.yaml", "-j", "1", "--no-cache", "--no-table",
        "--no-progress-bar", "--no-write",
    )  # fmt: skip
    # note: these don't touch each other's files, so they can run at the same time
    running = {
        "promptfoo": start(evaluation, env, PROMPTFOO_DIR),
        "redteam_config": start(
            promptfoo("validate", "config", "-c", "redteam.yaml"), env, PROMPTFOO_DIR
        ),
        "redteam_local": start(
            [sys.executable, "-m", "evals.check_redteam_local"], env, repo_root()
        ),
        "schema": start(pytest("tests/schema"), env, repo_root()),
    }
    if mode == "mock" and round_no == 1:
        # note: scripted answers prove nothing about attacks, this keeps the red team itself working
        running["redteam"] = start([sys.executable, "-m", "evals.redteam", "all"], env, repo_root())
    return {
        name: finish(process, LIMITS.get(name, DEFAULT_LIMIT)) for name, process in running.items()
    }


def score_trajectories(mode: Mode) -> int:
    args = pytest("evals/deepeval", "-m", "not live", "--tb=line")
    return finish(start(args, child_env(mode, 1), repo_root()), DEFAULT_LIMIT)


def judge(mode: Mode) -> int:
    args = pytest("evals/deepeval", "-m", "live", "--tb=short")
    return finish(start(args, child_env(mode, 1), repo_root()), LIMITS["judge"])


def forgive_model_misses(mode: Mode, checks: Mapping[str, int]) -> dict[str, int]:
    """In a live run the report decides on misses, a tool that broke still fails it."""
    if mode == "mock":
        return dict(checks)
    return {name: 0 if TEST_FAILED.get(name) == code else code for name, code in checks.items()}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    # note: a flag, so LLM_MODE=live in a .env can't turn `poe evals` into a paid run
    parser.add_argument("--live", action="store_true", help="use the real model, costs money")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--judge", action="store_true", help="live only: the 8 judged cases")
    parser.add_argument("--judge-only", action="store_true", help="live only: judge saved runs")
    parser.add_argument("--score-only", action="store_true", help="score the saved runs again")
    parser.add_argument("--cases", choices=get_args(CaseSet), default="all")
    parser.add_argument("--batch", help="live only: the name of the folder for these runs")
    add_reason_option(parser)
    args = parser.parse_args(argv)
    if (args.judge or args.judge_only) and not args.live:
        parser.error("the judge needs --live")
    mode: Mode = "live" if args.live else "mock"

    if args.batch and not (args.live and re.fullmatch(r"[a-z0-9-]+", args.batch)):
        parser.error("--batch is a short lower case name, and only for --live")
    if args.live and not args.batch and not args.score_only:
        parser.error("a new live run needs --batch, the runs of phase 07 stay as they are")
    # note: for this process and for the tools it starts
    os.environ["EVAL_CASES"] = args.cases
    os.environ["EVAL_BATCH"] = args.batch or ""
    sends = args.live and not args.score_only
    os.environ["EVAL_REASON"] = checked_reason(parser, args.reason, live=sends)

    if problems := find_problems():
        print("\n".join(problems), file=sys.stderr)
        return 1
    folder = results_dir(mode)
    if mode == "mock" and not args.score_only:
        # note: live runs are paid for, so they are only ever added to
        for name in ("runs.jsonl", "calls.jsonl"):
            (folder / name).unlink(missing_ok=True)

    checks: dict[str, int] = {}
    if args.judge_only:
        checks["judge"] = judge(mode)
    elif not args.score_only:
        first = max((r.round for r in load_runs(mode)), default=0) + 1
        try:
            for round_no in range(first, first + args.rounds):
                for name, code in run_round(mode, round_no).items():
                    checks[name] = checks.get(name) or code
        except ToolMissing as exc:
            print(exc, file=sys.stderr)
            return 1
        checks["trajectory"] = score_trajectories(mode)
        if args.judge:
            checks["judge"] = judge(mode)

    cases = selected_cases()
    runs = [r for r in load_runs(mode) if r.event_id in cases]
    report = build_report(mode, cases, runs, forgive_model_misses(mode, checks))
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report.model_dump(mode="json"), indent=2) + "\n"
    for path in [folder / "report.json"] + ([] if args.batch else [folder.parent / "latest.json"]):
        path.write_text(text, encoding="utf-8", newline="\n")
    print("\n" + as_text(report))
    return 1 if report.failed_because else 0


if __name__ == "__main__":
    raise SystemExit(main())
