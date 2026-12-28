"""Runs a case through the real graph once and saves it, so no tool pays for it a second time."""

import datetime as dt
import os
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Final, Literal

from pydantic import Field, JsonValue
from shipdesk_core.answers import LookupCall, ReviewReason
from shipdesk_core.benchmark import metered_client
from shipdesk_core.metering import CallRecord, Ledger
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import (
    Action,
    Contract,
    ExceptionEvent,
    NotificationReceipt,
    NotifyCustomerInput,
    ToolError,
    TriageResult,
)
from shipdesk_core.settings import Settings
from shipdesk_core.strict import SUBMIT_TOOL
from shipdesk_core.tools import ToolOutcome

from app.graph.checkpointer import open_persistence
from app.graph.runner import TriageRunner
from app.tools.gateway import ToolGateway
from app.tools.mcp_client import open_tools

REPORTS: Final = repo_root() / "evals" / "reports"
# note: the approved limits for phase 09, for all its live runs together. phase 07 had its own
MAX_REQUESTS: Final = 800
MAX_USD: Final = 0.60


class Step(Contract):
    turn: int  # which model reply asked for it
    name: str
    input: dict[str, JsonValue]
    is_error: bool
    # note: what the model got back. none in the runs of round 1, they were saved without it
    result: str | None = None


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


def _reports() -> Path:
    # note: tests use it to stay away from the real reports
    base = os.environ.get("EVAL_REPORTS_DIR")
    return Path(base) if base else REPORTS


def results_dir(mode: str) -> Path:
    """Each live batch has its own folder. The live runs of phase 07 stay as they are."""
    batch = os.environ.get("EVAL_BATCH")
    return _reports() / "phase09" / batch if batch and mode == "live" else _reports() / mode


def open_ledger(settings: Settings) -> Ledger:
    if settings.llm_mode == "mock":
        path = results_dir("mock") / "calls.jsonl"
        return Ledger(path, max_requests=1_000_000, max_usd=float("inf"))
    # note: one file for all batches, or every batch would start with a full budget
    path = _reports() / "phase09" / "calls.jsonl"
    return Ledger(path, max_requests=MAX_REQUESTS, max_usd=MAX_USD)


class RecordingTools:
    """Keeps every result, because the graph only saves which lookups it made."""

    def __init__(self, tools: ToolGateway) -> None:
        self._tools = tools
        self.results: list[tuple[str, object, str]] = []

    def lookup(self, name: str, tool_input: object) -> ToolOutcome:
        outcome = self._tools.lookup(name, tool_input)
        self.results.append((name, tool_input, outcome.model_dump_json()))
        return outcome

    def notify(self, request: NotifyCustomerInput) -> NotificationReceipt | ToolError:
        return self._tools.notify(request)

    def take(self, name: str, tool_input: object) -> str | None:
        # note: a refused tool never got here, so its lookup has no result
        if self.results and self.results[0][:2] == (name, tool_input):
            return self.results.pop(0)[2]
        return None


def _with_turns(
    lookups: Sequence[LookupCall], calls: Sequence[CallRecord], tools: RecordingTools
) -> list[Step]:
    # note: the graph saves lookups in one flat list, the meter knows which reply asked for them
    turns = [
        turn
        for turn, call in enumerate(calls)
        for name in call.tools_called
        if name != SUBMIT_TOOL["name"]
    ]
    return [
        Step(
            turn=turn,
            name=c.name,
            input=c.input,
            is_error=c.is_error,
            result=tools.take(c.name, c.input),
        )
        for turn, c in zip(turns, lookups, strict=True)
    ]


def run_event(
    event: ExceptionEvent, settings: Settings, ledger: Ledger, round_no: int = 1
) -> EvalRun:
    run_id = uuid.uuid4().hex
    before = len(ledger.records)
    view, error = None, None
    steps: list[Step] = []
    started = time.perf_counter()
    try:
        client = metered_client(settings, ledger, run_id, "specialist")
        # note: a fresh memory store per run, so no case can learn from another one
        with (
            open_persistence(settings) as persistence,
            open_tools(settings, persistence.store) as tools,
        ):
            recorder = RecordingTools(tools)
            view = TriageRunner(client, persistence, settings, recorder).start(event, run_id)
            steps = _with_turns(view.findings[0].lookups, ledger.records[before:], recorder)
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
        steps=steps,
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
