"""Runs all eval layers and exits non-zero on any regression, so CI can block a merge."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final, Literal

from shipdesk_core.paths import repo_root

from evals.cases import load_cases
from evals.record import load_runs, results_dir
from evals.report import as_text, build_report
from evals.validate_golden_cases import find_problems

PROMPTFOO_DIR: Final = repo_root() / "evals" / "promptfoo"
PROMPTFOO: Final = PROMPTFOO_DIR / "node_modules" / "promptfoo" / "dist" / "src" / "entrypoint.js"
# note: promptfoo uses 100 for a failed test, pytest uses 1. anything else means the tool broke
TEST_FAILED: Final = {"promptfoo": 100, "trajectory": 1}

Mode = Literal["mock", "live"]


class ToolMissing(RuntimeError):
    pass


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
        "DEEPEVAL_TELEMETRY_OPT_OUT": "1",
        "DEEPEVAL_DISABLE_DOTENV": "1",
    }


def promptfoo(*args: str) -> list[str]:
    node = shutil.which("node")
    if node is None or not PROMPTFOO.exists():
        raise ToolMissing("promptfoo is missing. Run `npm ci` in evals/promptfoo first.")
    return [node, str(PROMPTFOO), *args]


def pytest(*args: str) -> list[str]:
    return [sys.executable, "-m", "pytest", "-q", *args]


def start(command: list[str], env: Mapping[str, str], cwd: Path) -> "subprocess.Popen[bytes]":
    return subprocess.Popen(command, env=dict(env), cwd=cwd)  # noqa: S603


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
        "schema": start(pytest("tests/schema"), env, repo_root()),
    }
    return {name: process.wait() for name, process in running.items()}


def score_trajectories(mode: Mode) -> int:
    args = pytest("evals/deepeval", "-m", "not live", "--tb=line")
    return start(args, child_env(mode, 1), repo_root()).wait()


def judge(mode: Mode) -> int:
    args = pytest("evals/deepeval", "-m", "live", "--tb=short")
    return start(args, child_env(mode, 1), repo_root()).wait()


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
    args = parser.parse_args(argv)
    if (args.judge or args.judge_only) and not args.live:
        parser.error("the judge needs --live")
    mode: Mode = "live" if args.live else "mock"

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

    report = build_report(mode, load_cases(), load_runs(mode), forgive_model_misses(mode, checks))
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report.model_dump(mode="json"), indent=2) + "\n"
    for path in (folder / "report.json", folder.parent / "latest.json"):
        path.write_text(text, encoding="utf-8", newline="\n")
    print("\n" + as_text(report))
    return 1 if report.failed_because else 0


if __name__ == "__main__":
    raise SystemExit(main())
