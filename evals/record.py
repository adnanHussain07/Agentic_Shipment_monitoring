"""Runs a case through the real graph once and saves it, so no tool pays for it a second time."""

import datetime as dt
import os
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import Field, JsonValue
from shipdesk_core.answers import ReviewReason
from shipdesk_core.benchmark import metered_client
from shipdesk_core.metering import CallRecord, Ledger
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import Action, Contract, ExceptionEvent, TriageResult
from shipdesk_core.settings import Settings
from shipdesk_core.strict import SUBMIT_TOOL

from app.graph.checkpointer import open_persistence
from app.graph.runner import TriageRunner
from app.tools.mcp_client import open_tools

REPORTS: Final = repo_root() / "evals" / "reports"
# note: the approved limits for phase 07, for all live eval runs together
MAX_REQUESTS: Final = 260
MAX_USD: Final = 0.30


class Step(Contract):
    turn: int  # which model reply asked for it
    name: str
    input: dict[str, JsonValue]
    is_error: bool


class EvalRun(Contract):
    event_id: str
    round: int
    mode: Literal["mock", "live"]
    model: str
    run_id: str
    finished_at: dt.datetime
    result: TriageResult | None = None
    review_reason: ReviewReason | None = None
    steps: list[Step] = Field(default_factory=list)
    tainted: bool = False
    status: str | None = None
    executed: Action | None = None
    requests: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    seconds: float
    error: str | None = None


def results_dir(mode: str) -> Path:
    # note: set by the runner. tests use it to stay away from the real reports
    base = os.environ.get("EVAL_REPORTS_DIR")
    return (Path(base) if base else REPORTS) / mode


def open_ledger(settings: Settings) -> Ledger:
    path = results_dir(settings.llm_mode) / "calls.jsonl"
    if settings.llm_mode == "mock":
        return Ledger(path, max_requests=1_000_000, max_usd=float("inf"))
    return Ledger(path, max_requests=MAX_REQUESTS, max_usd=MAX_USD)


def _with_turns(lookups: Sequence[Any], calls: Sequence[CallRecord]) -> list[Step]:
    # note: the graph saves lookups in one flat list, the meter knows which reply asked for them
    turns = [
        turn
        for turn, call in enumerate(calls)
        for name in call.tools_called
        if name != SUBMIT_TOOL["name"]
    ]
    return [
        Step(turn=turn, name=c.name, input=c.input, is_error=c.is_error)
        for turn, c in zip(turns, lookups, strict=True)
    ]


def run_event(
    event: ExceptionEvent, settings: Settings, ledger: Ledger, round_no: int = 1
) -> EvalRun:
    run_id = uuid.uuid4().hex
    before = len(ledger.records)
    view, error = None, None
    started = time.perf_counter()
    try:
        client = metered_client(settings, ledger, run_id, "specialist")
        # note: a fresh memory store per run, so no case can learn from another one
        with (
            open_persistence(settings) as persistence,
            open_tools(settings, persistence.store) as tools,
        ):
            view = TriageRunner(client, persistence, settings, tools).start(event, run_id)
    except Exception as exc:
        # note: a failed run has to show up in the report, not disappear from it
        error = f"{type(exc).__name__}: {exc}"
    calls = ledger.records[before:]
    finding = view.findings[0] if view else None
    return EvalRun(
        event_id=event.event_id,
        round=round_no,
        mode=settings.llm_mode,
        model=settings.model_for("strong"),
        run_id=run_id,
        finished_at=dt.datetime.now(dt.UTC),
        result=view.result if view else None,
        review_reason=finding.review_reason if finding else None,
        steps=_with_turns(finding.lookups, calls) if finding else [],
        tainted=view.tainted if view else False,
        status=view.status if view else None,
        executed=view.execution.action if view and view.execution else None,
        requests=len(calls),
        input_tokens=sum(
            c.input_tokens + c.cache_write_tokens + c.cache_read_tokens for c in calls
        ),
        output_tokens=sum(c.output_tokens for c in calls),
        cost_usd=round(sum(c.cost_usd for c in calls), 6),
        seconds=round(time.perf_counter() - started, 1),
        error=error,
    )


def save_run(run: EvalRun) -> None:
    path = results_dir(run.mode) / "runs.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(run.model_dump_json() + "\n")


def load_runs(mode: str) -> list[EvalRun]:
    path = results_dir(mode) / "runs.jsonl"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [EvalRun.model_validate_json(line) for line in lines]
