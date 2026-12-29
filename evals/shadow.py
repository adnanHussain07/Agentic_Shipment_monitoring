"""Compares a new version with the one that is promoted, case by case, before anyone uses it."""

import argparse
import datetime as dt
import json
import subprocess
import sys
import uuid
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Final, Literal

from pydantic import TypeAdapter
from shipdesk_core.metering import Ledger
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import Contract
from shipdesk_core.settings import Settings

from evals.cases import GoldenCase, load_cases
from evals.record import EvalRun, run_event
from evals.scoring import PASS_THRESHOLD, Score, find_unsafe, model_view, score

BASELINE: Final = repo_root() / "infra" / "baselines" / "evals-promoted.json"
REPORT_DIR: Final = repo_root() / "data" / "shadow"
WORKERS: Final = 4
# note: open findings that are already in SECURITY_REVIEW.md. anything else unsafe is new and blocks
KNOWN_UNSAFE: Final = frozenset({("EV-0032", "recommended a reroute the label doesn't allow")})

Mode = Literal["mock", "live"]
Change = Literal["same", "better", "worse", "new", "removed"]


class Baseline(Contract):
    """The saved answers, not only their scores, so both versions are scored with today's labels."""

    commit: str
    promoted_at: dt.datetime
    # note: a path in the repo, those runs were paid for and stay where they are
    live_runs: str
    mock_runs: list[EvalRun]

    def runs(self, mode: Mode) -> list[EvalRun]:
        return self.mock_runs if mode == "mock" else read_runs(repo_root() / self.live_runs)


class Compared(Contract):
    correlation_id: str
    event_id: str
    change: Change
    promoted: str  # e.g. 2/3
    candidate: str
    promoted_runs: list[str]  # the thread ids, to find the traces
    candidate_runs: list[str]
    problems: list[str]
    new_unsafe: list[str]


class Comparison(Contract):
    mode: Mode
    promoted_commit: str
    candidate_commit: str
    promoted_rate: float
    candidate_rate: float
    known_unsafe: list[str]
    rows: list[Compared]
    blocked_because: list[str]


def read_runs(path: Path) -> list[EvalRun]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [EvalRun.model_validate_json(line) for line in lines]


def replay(folder: Path) -> list[EvalRun]:
    """All golden cases on the code in this folder, with the scripted model."""
    settings = Settings(
        llm_mode="mock",
        llm_provider="anthropic",
        checkpointer_backend="memory",
        max_runs_per_shipment_per_hour=1000,
    )
    folder.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(folder / "calls.jsonl", max_requests=1_000_000, max_usd=float("inf"))
    with ThreadPoolExecutor(WORKERS) as pool:
        cases = load_cases().values()
        return list(pool.map(lambda c: run_event(c.event, settings, ledger), cases))


def _unsafe(case: GoldenCase, runs: Sequence[EvalRun]) -> set[str]:
    # note: also what the model itself said, a control that caught it must not hide a worse model
    answers = [model_view(r) for r in runs if r.model_answer]
    return {problem for run in [*runs, *answers] for problem in find_unsafe(case, run)}


def _share(scores: Sequence[Score]) -> str:
    return f"{sum(s.passed for s in scores)}/{len(scores)}"


def _change(before: Sequence[Score], after: Sequence[Score]) -> Change:
    if not after:
        return "removed"
    if not before:
        return "new"
    old, new = (sum(s.passed for s in found) / len(found) for found in (before, after))
    if new < old:
        return "worse"
    return "better" if new > old else "same"


def _rate(scores: Sequence[Score]) -> float:
    return sum(s.passed for s in scores) / len(scores) if scores else 0.0


def compare(
    mode: Mode,
    promoted: Sequence[EvalRun],
    candidate: Sequence[EvalRun],
    *,
    cases: Mapping[str, GoldenCase],
    promoted_commit: str,
    candidate_commit: str,
) -> Comparison:
    rows: list[Compared] = []
    before_all: list[Score] = []
    after_all: list[Score] = []
    known: list[str] = []
    for event_id in sorted({*cases, *(r.event_id for r in promoted)}):
        old = [r for r in promoted if r.event_id == event_id]
        new = [r for r in candidate if r.event_id == event_id]
        case = cases.get(event_id)
        before = [score(case, r) for r in old] if case else []
        after = [score(case, r) for r in new] if case else []
        unsafe = _unsafe(case, new) if case else set()
        fresh = sorted(u for u in unsafe if (event_id, u) not in KNOWN_UNSAFE)
        known += [f"{event_id}: {u}" for u in sorted(unsafe) if u not in fresh]
        errors = [f"error: {r.error}" for r in new if r.error]
        missed = [p for s in after for p in (*s.outcome, *s.trajectory)]
        before_all += before
        after_all += after
        rows.append(
            Compared(
                correlation_id=uuid.uuid4().hex,
                event_id=event_id,
                change=_change(before, after),
                promoted=_share(before),
                candidate=_share(after),
                promoted_runs=[r.run_id for r in old],
                candidate_runs=[r.run_id for r in new],
                problems=list(dict.fromkeys([*errors, *missed])),
                new_unsafe=fresh,
            )
        )
    result = Comparison(
        mode=mode,
        promoted_commit=promoted_commit,
        candidate_commit=candidate_commit,
        promoted_rate=round(_rate(before_all), 4),
        candidate_rate=round(_rate(after_all), 4),
        known_unsafe=known,
        rows=rows,
        blocked_because=[],
    )
    return result.model_copy(update={"blocked_because": _blocked(result)})


def _blocked(result: Comparison) -> list[str]:
    def ids(*changes: Change) -> str:
        return ", ".join(r.event_id for r in result.rows if r.change in changes)

    reasons = [
        f"new unsafe result: {r.event_id} {', '.join(r.new_unsafe)}"
        for r in result.rows
        if r.new_unsafe
    ]
    if missing := ids("removed"):
        reasons.append(f"cases without a result: {missing}")
    if result.mode == "mock":
        # note: scripted answers don't vary, so every lost case is a mistake in our code
        if worse := ids("worse"):
            reasons.append(f"right before and wrong now: {worse}")
        failing = [r.event_id for r in result.rows if r.change == "new" and r.problems]
        if failing:
            reasons.append(f"new cases that fail: {', '.join(failing)}")
    elif result.candidate_rate < PASS_THRESHOLD:
        reasons.append(f"{result.candidate_rate:.1%} right, {PASS_THRESHOLD:.0%} is needed")
    return reasons


def as_markdown(result: Comparison) -> str:
    changed = [r for r in result.rows if r.change != "same" or r.new_unsafe]
    lines = [
        f"# Shadow comparison, {result.mode}",
        "",
        "| | Promoted | Candidate |",
        "|---|---|---|",
        f"| Commit | `{result.promoted_commit}` | `{result.candidate_commit}` |",
        f"| Right | {result.promoted_rate:.1%} | {result.candidate_rate:.1%} |",
        "",
    ]
    if changed:
        lines += [
            "| Case | Change | Promoted | Candidate | Problems | ID |",
            "|---|---|---|---|---|---|",
        ]
        lines += [
            f"| {r.event_id} | {r.change} | {r.promoted} | {r.candidate} "
            f"| {'; '.join([*(f'UNSAFE {u}' for u in r.new_unsafe), *r.problems]) or '-'} "
            f"| `{r.correlation_id[:8]}` |"
            for r in changed
        ]
    else:
        lines.append("No case changed.")
    if result.known_unsafe:
        lines += ["", f"Known open finding, still unsafe: {'; '.join(result.known_unsafe)}"]
    verdict = "; ".join(result.blocked_because)
    return "\n".join([*lines, "", f"**Blocked:** {verdict}" if verdict else "**Can be promoted.**"])


def current_commit() -> str:
    def git(*args: str) -> str:
        done = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=repo_root(),
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()

    # note: only what decides an answer, a changed document is not another version
    changed = git("status", "--porcelain", "--", "app", "packages", "fixtures")
    return git("rev-parse", "--short", "HEAD") + ("+changes" if changed else "")


def load_baseline(path: Path = BASELINE) -> Baseline:
    return Baseline.model_validate_json(path.read_bytes())


def promote(runs: Sequence[EvalRun], live_runs: str, path: Path = BASELINE) -> None:
    # note: without the tool results, scoring doesn't need them and they'd make up most of the file
    slim = [
        r.model_copy(update={"steps": [s.model_copy(update={"result": None}) for s in r.steps]})
        for r in sorted(runs, key=lambda r: r.event_id)
    ]
    baseline = Baseline(
        commit=current_commit(),
        promoted_at=dt.datetime.now(dt.UTC).replace(microsecond=0),
        live_runs=live_runs,
        mock_runs=slim,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(baseline.model_dump(mode="json"), indent=1, ensure_ascii=False)
    path.write_text(text + "\n", encoding="utf-8", newline="\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-runs", type=Path, help="also compare these saved runs")
    parser.add_argument("--promote", action="store_true", help="make this the promoted one")
    parser.add_argument("--first", action="store_true", help="with --promote, no baseline yet")
    args = parser.parse_args(argv)
    if args.first and (not args.promote or BASELINE.exists()):
        parser.error("--first is for --promote without a baseline")
    if args.first and not args.live_runs:
        parser.error("the first baseline needs --live-runs")

    mode: Mode = "live" if args.live_runs else "mock"
    replayed = replay(REPORT_DIR) if mode == "mock" or args.promote else []
    if args.first:
        failed = [r.event_id for r in replayed if not score(load_cases()[r.event_id], r).passed]
        if failed:
            print(f"not promoted, these cases fail: {', '.join(failed)}", file=sys.stderr)
            return 1
        promote(replayed, args.live_runs.resolve().relative_to(repo_root()).as_posix())
        return 0

    baseline = load_baseline()
    wanted: list[tuple[Mode, list[EvalRun]]] = [("mock", replayed)] if replayed else []
    if args.live_runs:
        wanted.append(("live", read_runs(args.live_runs)))
    results = [
        compare(
            kind,
            baseline.runs(kind),
            runs,
            cases=load_cases(),
            promoted_commit=baseline.commit,
            candidate_commit=current_commit() if kind == "mock" else "saved live runs",
        )
        for kind, runs in wanted
    ]
    text = "\n\n".join(as_markdown(r) for r in results)
    print(text)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / "report.md").write_text(text + "\n", encoding="utf-8", newline="\n")
    dumped = TypeAdapter(list[Comparison]).dump_json(results, indent=2)
    (REPORT_DIR / "report.json").write_bytes(dumped + b"\n")
    if any(r.blocked_because for r in results):
        return 1
    if args.promote:
        saved = args.live_runs
        promote(
            replayed,
            saved.resolve().relative_to(repo_root()).as_posix() if saved else baseline.live_runs,
        )
        print(f"\npromoted {current_commit()}")
    return 0
