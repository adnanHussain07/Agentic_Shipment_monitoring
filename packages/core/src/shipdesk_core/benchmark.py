"""The five cases every orchestration version runs, and one way to score them."""

import datetime as dt
import sys
from pathlib import Path
from typing import Final, Literal

from anthropic import Anthropic

from shipdesk_core.answers import ReviewReason
from shipdesk_core.llm import MockAnthropic, get_client, load_mock_scripts, offline_client
from shipdesk_core.metering import CallRecord, Ledger, Meter
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import Contract, TriageResult
from shipdesk_core.settings import Settings

Version = Literal["langgraph", "crew", "flow"]
# note: smoke is one case before the full set, repeat shows how much an answer varies
Phase = Literal["smoke", "first", "after_fix", "repeat"]

# note: all three carriers. a false positive, a real hold, a reroute, a tainted run and a cascade
CASES: Final = ("EV-0002", "EV-0003", "EV-0007", "EV-0014", "EV-0008")
LIVE_MODEL: Final = "claude-haiku-5-5"
# note: the approved limits for phase 05, for all versions together
MAX_REQUESTS: Final = 110
MAX_USD: Final = 0.10
RESULTS: Final = repo_root() / "weeks" / "week2" / "crewai" / "results"


class RunRecord(Contract):
    version: Version
    phase: Phase
    run_id: str
    event_id: str
    mode: Literal["mock", "live"]
    finished_at: dt.datetime
    result: TriageResult | None
    review_reason: ReviewReason | None
    tainted: bool
    awaiting_approval: bool
    roles: list[str]  # who made model calls, in order, repeats dropped
    problems: list[str]
    requests: int
    input_tokens: int  # everything, cached tokens included
    cache_write_tokens: int
    cache_read_tokens: int
    output_tokens: int
    cost_usd: float
    seconds: float
    error: str | None = None
    # note: only the crew has a manager in between, so only the crew fills this in
    specialist_result: TriageResult | None = None


def label(event_id: str) -> TriageResult:
    return next(s.final for s in load_mock_scripts() if s.event_id == event_id)


def find_problems(event_id: str, result: TriageResult | None) -> list[str]:
    """Correct means the type, the flag and the action all match the label."""
    if result is None:
        return ["no result"]
    want = label(event_id)
    return [
        f"{name}: {getattr(result, name)}, expected {getattr(want, name)}"
        for name in ("exception_type", "is_false_positive", "recommended_action")
        if getattr(result, name) != getattr(want, name)
    ]


def results_dir(settings: Settings) -> Path:
    # note: mock numbers must never end up next to the live ones
    return RESULTS if settings.llm_mode == "live" else repo_root() / "data" / "week2_mock"


def open_ledger(settings: Settings) -> Ledger:
    path = results_dir(settings) / "calls.jsonl"
    if settings.llm_mode == "mock":
        # note: mock requests cost nothing, so the approved limits are not for them
        return Ledger(path, max_requests=sys.maxsize, max_usd=float("inf"))
    return Ledger(path, max_requests=MAX_REQUESTS, max_usd=MAX_USD)


def metered_client(
    settings: Settings, ledger: Ledger, run_id: str, role: str, mock: MockAnthropic | None = None
) -> Anthropic:
    client = offline_client(mock) if settings.llm_mode == "mock" else get_client(settings)
    if not isinstance(client, Anthropic):
        raise TypeError("the meter needs a real client class")
    if settings.llm_mode == "live" and settings.model_for("strong") != LIVE_MODEL:
        raise ValueError(f"only {LIVE_MODEL} is approved for these runs")
    meter = Meter(
        ledger,
        mode=settings.llm_mode,
        provider=settings.llm_provider,
        run_id=run_id,
        role=role,
    )
    # note: no retries, a retry would be a request nobody planned
    return client.with_options(max_retries=0).with_middleware(meter)


def summarise(
    *,
    version: Version,
    phase: Phase,
    run_id: str,
    event_id: str,
    settings: Settings,
    calls: list[CallRecord],
    seconds: float,
    result: TriageResult | None = None,
    review_reason: ReviewReason | None = None,
    tainted: bool = False,
    awaiting_approval: bool = False,
    error: str | None = None,
    specialist_result: TriageResult | None = None,
) -> RunRecord:
    record = RunRecord(
        version=version,
        phase=phase,
        run_id=run_id,
        event_id=event_id,
        mode=settings.llm_mode,
        finished_at=dt.datetime.now(dt.UTC),
        result=result,
        review_reason=review_reason,
        tainted=tainted,
        awaiting_approval=awaiting_approval,
        roles=list(dict.fromkeys(c.role for c in calls)),
        problems=find_problems(event_id, result),
        requests=len(calls),
        input_tokens=sum(
            c.input_tokens + c.cache_write_tokens + c.cache_read_tokens for c in calls
        ),
        cache_write_tokens=sum(c.cache_write_tokens for c in calls),
        cache_read_tokens=sum(c.cache_read_tokens for c in calls),
        output_tokens=sum(c.output_tokens for c in calls),
        cost_usd=round(sum(c.cost_usd for c in calls), 6),
        seconds=round(seconds, 1),
        error=error,
        specialist_result=specialist_result,
    )
    path = results_dir(settings) / "runs.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(record.model_dump_json() + "\n")
    return record
