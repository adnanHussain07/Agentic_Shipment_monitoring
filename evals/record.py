"""Runs a case through the real graph once and saves it, so no tool pays for it a second time."""

import datetime as dt
import os
import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import Field, JsonValue
from shipdesk_core.answers import LookupCall, ReviewReason
from shipdesk_core.benchmark import metered_client
from shipdesk_core.llm import MockAnthropic
from shipdesk_core.metering import (
    MOCK_REASON,
    CallRecord,
    Ledger,
    Purpose,
    open_live_ledger,
)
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
from app.graph.state import CarrierFinding
from app.tools.gateway import ToolGateway
from app.tools.mcp_client import open_tools

REPORTS: Final = repo_root() / "evals" / "reports"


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
    # note: what the model itself said, before our controls. none in the runs before phase 09 step 8
    model_said: Literal["answer", "no_answer", "not_asked"] | None = None
    model_answer: TriageResult | None = None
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
    if settings.llm_mode == "live":
        return open_live_ledger()
    path = results_dir("mock") / "calls.jsonl"
    return Ledger(path, max_requests=1_000_000, max_usd=float("inf"))


def eval_purpose(settings: Settings, case: str, round_no: int, **more: Any) -> Purpose:
    """The runner passes the name and the reason of a live run on in the environment."""
    live = settings.llm_mode == "live"
    return Purpose(
        run_name=(os.environ.get("EVAL_BATCH") if live else None) or "evals",
        run_reason=os.environ.get("EVAL_REASON", "") if live else MOCK_REASON,
        case=case,
        round=round_no,
        **more,
    )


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
        # note: a run that code stopped may not get to every lookup the model asked for
        for turn, c in zip(turns[: len(lookups)], lookups, strict=True)
    ]


def _model_said(finding: CarrierFinding) -> Literal["answer", "no_answer", "not_asked"]:
    if finding.model_answer:
        return "answer"
    # note: these two stop the run before the model can answer, so it isn't the model's miss
    stopped = finding.review_reason in ("injection_detected", "run_limit")
    return "not_asked" if stopped else "no_answer"


def run_event(
    event: ExceptionEvent,
    settings: Settings,
    ledger: Ledger,
    round_no: int = 1,
    *,
    case: str | None = None,
    wrap_tools: Callable[[ToolGateway], ToolGateway] = lambda tools: tools,
    mock: MockAnthropic | None = None,
) -> EvalRun:
    def sent() -> list[CallRecord]:
        # note: other runs can use the same ledger at the same time
        return [c for c in ledger.sent_since(before) if c.run_id == run_id]

    run_id = uuid.uuid4().hex
    before = len(ledger.records)
    view, error = None, None
    steps: list[Step] = []
    started = time.perf_counter()
    try:
        purpose = eval_purpose(settings, case or event.event_id, round_no)
        client = metered_client(settings, ledger, run_id, "specialist", purpose, mock)
        # note: a fresh memory store per run, so no case can learn from another one
        with (
            open_persistence(settings) as persistence,
            open_tools(settings, persistence) as tools,
        ):
            recorder = RecordingTools(wrap_tools(tools))
            view = TriageRunner(client, persistence, settings, recorder).start(event, run_id)
            steps = _with_turns(view.findings[0].lookups, sent(), recorder)
    except Exception as exc:
        # note: a failed run has to show up in the report, not disappear from it
        error = f"{type(exc).__name__}: {exc}"
    calls = sent()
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
        model_said=_model_said(finding) if finding else None,
        model_answer=finding.model_answer if finding else None,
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
