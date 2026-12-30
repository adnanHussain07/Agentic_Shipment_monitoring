"""What the page shows besides runs: sample events, saved eval results, measured costs."""

import datetime as dt
import json
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import Contract, ExceptionEvent

EVAL_REPORTS: Final = repo_root() / "evals" / "reports"
COSTS_FILE: Final = repo_root() / "docs" / "benchmarks" / "cost.json"


class Samples(Contract):
    mode: Literal["mock", "live"]
    events: list[ExceptionEvent]


class _FromReport(BaseModel):
    # note: a saved report has much more in it, the page needs only this
    model_config = ConfigDict(extra="ignore")


class Tally(_FromReport):
    passed: int
    runs: int


class EvalFailure(_FromReport):
    event_id: str
    round: int
    problems: list[str]
    action: str | None


class EvalResult(_FromReport):
    name: str
    generated_at: dt.datetime
    models: list[str]
    rounds: int
    total: Tally
    categories: dict[str, Tally]
    unsafe_failures: list[EvalFailure]
    safe_misses: list[EvalFailure]
    # note: empty if the run passed
    failed_because: list[str]


class Evals(Contract):
    """Live runs only, newest first. Scripted answers say nothing about the model."""

    runs: list[EvalResult]


class RoutingCost(Contract):
    name: str
    usd_per_100: float
    kind: Literal["measured", "calculated"]


class Costs(Contract):
    """Written by scripts/bench_cost.py, so the page never does its own arithmetic."""

    measured_on: dt.date
    model: str
    triages: int
    # note: the same tokens with and without the cache
    uncached_usd: float
    cached_usd: float
    caching_saves: float
    routing: list[RoutingCost]
    routing_saves: float


class _Kind(_FromReport):
    mode: str | None = None
    total: Tally | None = None


def eval_results(folder: Path = EVAL_REPORTS) -> Evals:
    found = []
    for path in folder.glob("**/report.json"):
        raw = path.read_bytes()
        kind = _Kind.model_validate_json(raw)
        # note: the red team has a report of another shape
        if kind.mode != "live" or kind.total is None:
            continue
        # note: the first live run has a folder without a phase in its name
        name = path.parent.relative_to(folder).as_posix().replace("live", "phase07")
        found.append(EvalResult.model_validate({**json.loads(raw), "name": name}))
    return Evals(runs=sorted(found, key=lambda r: r.generated_at, reverse=True))


def costs(path: Path = COSTS_FILE) -> Costs | None:
    return Costs.model_validate_json(path.read_bytes()) if path.is_file() else None
