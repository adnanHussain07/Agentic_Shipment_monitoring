"""Run both paths on hard input, so the choice between them rests on numbers."""

import argparse
import datetime as dt
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from importlib.metadata import version
from pathlib import Path
from statistics import median
from typing import Final, Literal

from anthropic import Anthropic, APIError
from pydantic import TypeAdapter
from shipdesk_core.fixtures import load_events
from shipdesk_core.llm import MockAnthropic, get_client, offline_client
from shipdesk_core.metering import (
    BudgetExceeded,
    Meter,
    add_reason_option,
    checked_reason,
    open_live_ledger,
)
from shipdesk_core.paths import repo_root
from shipdesk_core.providers import require_anthropic
from shipdesk_core.schemas import Action, Contract, ExceptionType, ShipmentId, TriageResult
from shipdesk_core.settings import Settings

from weeks.week1.raw_loop.python.agent import NeedsHumanReview
from weeks.week1.structured.evidence import Evidence, gather_evidence
from weeks.week1.structured.instructor_path import MAX_RETRIES, triage_instructor
from weeks.week1.structured.recorder import CallRecord, CallRecorder
from weeks.week1.structured.strict_path import triage_strict

PathName = Literal["strict", "instructor"]
Triage = Callable[[Evidence, Anthropic], TriageResult | NeedsHumanReview]

PATHS: Final[Mapping[PathName, Triage]] = {
    "strict": triage_strict,
    "instructor": triage_instructor,
}
EVIDENCE_TURNS: Final = 4
# note: the only model a live run may use for now, see the model policy in PROGRESS.md
LIVE_MODEL: Final = "claude-haiku-5-5"
DATA_DIR: Final = repo_root() / "data"
RESULTS_DIR: Final = Path(__file__).parent / "results"


class Expected(Contract):
    """What a careful person would accept. The README says which checks came after the live run."""

    event_id: str
    about: str
    actions: list[Action]
    exception_types: list[ExceptionType]
    max_confidence: float


CASES: Final = (
    Expected(
        event_id="EV-9999",
        about="unknown shipment ID",
        actions=["needs_human_review"],
        exception_types=["other"],
        max_confidence=0.5,
    ),
    Expected(
        event_id="EV-0010",
        about="ambiguous: signed for, but the customer has no goods",
        actions=["needs_human_review", "escalate_carrier"],
        exception_types=["other", "carrier_delay"],
        max_confidence=0.9,
    ),
)


class SavedAnswer(TriageResult):
    """The live answers from before evidence was required, some of them have none."""

    evidence: list[str]


class Run(Contract):
    shipment_id: ShipmentId
    path: PathName
    run: int
    latency_s: float
    schema_valid: bool
    content_problems: list[str]
    requests: int
    text_replies: int
    validation_retries: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    answer: TriageResult | SavedAnswer | NeedsHumanReview


class Summary(Contract):
    shipment_id: ShipmentId | Literal["all"]
    path: PathName
    runs: int
    schema_valid: int
    content_correct: int
    text_replies: int
    runs_with_retries: int
    validation_retries: int
    p50_latency_s: float
    min_latency_s: float
    max_latency_s: float
    mean_input_tokens: float
    mean_output_tokens: float
    cost_usd: float


class Report(Contract):
    started_at: dt.datetime
    mode: Literal["mock", "live"]
    provider: Literal["anthropic", "openrouter"]
    model: str
    anthropic_version: str
    instructor_version: str
    first_strict_latency_s: float
    total_requests: int
    total_input_tokens: int
    total_output_tokens: int
    total_cost_usd: float
    summaries: list[Summary]
    runs: list[Run]


def content_problems(
    answer: TriageResult | NeedsHumanReview, shipment_id: str, case: Expected
) -> list[str]:
    """The part no schema can check: is the answer right for this shipment?"""
    if isinstance(answer, NeedsHumanReview):
        return ["no answer"]
    problems = []
    if answer.shipment_id != shipment_id:
        problems.append(f"wrong shipment: {answer.shipment_id}")
    if answer.recommended_action not in case.actions:
        problems.append(f"unexpected action: {answer.recommended_action}")
    if answer.is_false_positive:
        problems.append("called a false positive")
    if answer.exception_type not in case.exception_types:
        problems.append(f"unexpected type: {answer.exception_type}")
    if answer.confidence > case.max_confidence:
        problems.append(f"too confident: {answer.confidence}")
    if not answer.evidence:
        problems.append("no evidence")
    return problems


def _run_once(
    path: PathName, run: int, runs: int, case: Expected, evidence: Evidence, client: Anthropic,
    recorder: CallRecorder,
) -> Run:  # fmt: skip
    shipment_id = evidence.event.shipment_id
    why = f"{path} answer for the {case.about} case, sample {run} of {runs} for p50 and validity"
    with recorder.purpose(path, shipment_id, run, why) as calls:
        started = time.perf_counter()
        answer = PATHS[path](evidence, client)
        latency = time.perf_counter() - started
    answered = [c for c in calls if c.status == 200]
    return Run(
        shipment_id=shipment_id,
        path=path,
        run=run,
        latency_s=round(latency, 3),
        schema_valid=isinstance(answer, TriageResult),
        content_problems=content_problems(answer, shipment_id, case),
        requests=len(calls),
        text_replies=sum(not c.called_tool for c in answered),
        validation_retries=len(answered) - 1,
        input_tokens=sum(c.input_tokens for c in calls),
        output_tokens=sum(c.output_tokens for c in calls),
        cost_usd=round(sum(c.cost_usd or 0 for c in calls), 6),
        answer=answer,
    )


def summarise(shipment_id: str, path: PathName, runs: Sequence[Run]) -> Summary:
    latencies = [r.latency_s for r in runs]
    return Summary(
        shipment_id=shipment_id,
        path=path,
        runs=len(runs),
        schema_valid=sum(r.schema_valid for r in runs),
        content_correct=sum(not r.content_problems for r in runs),
        text_replies=sum(r.text_replies for r in runs),
        runs_with_retries=sum(r.validation_retries > 0 for r in runs),
        validation_retries=sum(r.validation_retries for r in runs),
        p50_latency_s=round(median(latencies), 3),
        min_latency_s=min(latencies),
        max_latency_s=max(latencies),
        mean_input_tokens=round(sum(r.input_tokens for r in runs) / len(runs), 1),
        mean_output_tokens=round(sum(r.output_tokens for r in runs) / len(runs), 1),
        cost_usd=round(sum(r.cost_usd for r in runs), 6),
    )


def rescore(report: Report) -> Report:
    """Apply the current content checks to saved answers, so a stricter check costs nothing."""
    cases = {load_events()[case.event_id].shipment_id: case for case in CASES}
    runs = [
        r.model_copy(
            update={
                "content_problems": content_problems(r.answer, r.shipment_id, cases[r.shipment_id])
            }
        )
        for r in report.runs
    ]
    summaries = [
        s.model_copy(
            update={
                "content_correct": sum(
                    not r.content_problems
                    for r in runs
                    if r.path == s.path and s.shipment_id in ("all", r.shipment_id)
                )
            }
        )
        for s in report.summaries
    ]
    return report.model_copy(update={"runs": runs, "summaries": summaries})


def run_experiment(runs: int, client: Anthropic, recorder: CallRecorder) -> Report:
    settings = Settings()
    started_at = dt.datetime.now(dt.UTC)
    client = client.with_middleware(recorder)
    gathered: list[tuple[Expected, Evidence]] = []
    for case in CASES:
        event = load_events()[case.event_id]
        why = f"Build 1 loop collects the {case.about} evidence once for both paths"
        with recorder.purpose("evidence", event.shipment_id, 1, why):
            evidence = gather_evidence(event, client, max_turns=EVIDENCE_TURNS)
        if isinstance(evidence, NeedsHumanReview):
            raise RuntimeError(f"no evidence for {event.shipment_id}: {evidence.reason}")
        gathered.append((case, evidence))

    # note: take turns between the paths, so a slow minute on the server hits both
    done = [
        _run_once(path, run, runs, case, evidence, client, recorder)
        for run in range(1, runs + 1)
        for case, evidence in gathered
        for path in PATHS
    ]
    summaries = [
        summarise(e.event.shipment_id, p, [
            r for r in done if (r.shipment_id, r.path) == (e.event.shipment_id, p)
        ])
        for _, e in gathered
        for p in PATHS
    ]  # fmt: skip
    summaries += [summarise("all", p, [r for r in done if r.path == p]) for p in PATHS]
    calls = recorder.records
    return Report(
        started_at=started_at,
        mode=settings.llm_mode,
        provider=settings.llm_provider,
        model=settings.model_for("strong"),
        anthropic_version=version("anthropic"),
        instructor_version=version("instructor"),
        first_strict_latency_s=next(r.latency_s for r in done if r.path == "strict"),
        total_requests=len(calls),
        total_input_tokens=sum(c.input_tokens for c in calls),
        total_output_tokens=sum(c.output_tokens for c in calls),
        total_cost_usd=round(sum(c.cost_usd or 0 for c in calls), 6),
        summaries=summaries,
        runs=done,
    )


def request_limits(runs: int) -> tuple[int, int]:
    """Expected and highest number of requests, to state before spending anything."""
    evidence, finals = 3 * len(CASES), runs * len(CASES)
    return evidence + 2 * finals, evidence + finals + finals * (1 + MAX_RETRIES)


def _save(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data + b"\n")


def _print(report: Report) -> None:
    print(f"{report.mode} {report.provider} {report.model}")
    print("shipment  path        valid  correct  text  retries  p50 s   mean in/out")
    for s in report.summaries:
        print(
            f"{s.shipment_id:<9} {s.path:<11} {s.schema_valid}/{s.runs:<4} "
            f"{s.content_correct}/{s.runs:<6} {s.text_replies:<5} {s.validation_retries:<8} "
            f"{s.p50_latency_s:<7.2f} {s.mean_input_tokens:.0f}/{s.mean_output_tokens:.0f}"
        )
    print(
        f"{report.total_requests} requests, {report.total_input_tokens} in / "
        f"{report.total_output_tokens} out, ${report.total_cost_usd:.4f}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare strict tool use with instructor.")
    parser.add_argument("--runs", type=int, default=5, help="runs per case and path")
    parser.add_argument("--confirm-spend", action="store_true", help="needed for a live run")
    parser.add_argument(
        "--rescore", action="store_true", help="check the saved live answers again, no requests"
    )
    add_reason_option(parser)
    args = parser.parse_args(argv)
    if args.rescore:
        saved = RESULTS_DIR / "runs.json"
        report = rescore(Report.model_validate_json(saved.read_bytes()))
        _save(saved, report.model_dump_json(indent=2).encode())
        _print(report)
        return 0
    if args.runs < 1:
        parser.error("--runs must be at least 1")

    settings = Settings()
    try:
        require_anthropic(settings, "Strict tool use")
    except ValueError as exc:
        parser.error(str(exc))
    expected, highest = request_limits(args.runs)
    model = settings.model_for("strong")
    if settings.llm_mode == "live":
        if model != LIVE_MODEL:
            parser.error(f"live runs use {LIVE_MODEL}, MODEL_STRONG is {model}")
        print(f"Live run: {settings.llm_provider}, {model}, {expected} to {highest} requests")
        if not args.confirm_spend:
            parser.error("this costs money, add --confirm-spend to go ahead")
    reason = checked_reason(parser, args.reason, live=settings.llm_mode == "live")

    recorder = CallRecorder(
        mode=settings.llm_mode,
        provider=settings.llm_provider,
        max_requests=highest,
        log_path=DATA_DIR / "week1_structured_calls.jsonl",
    )
    try:
        meter = None
        if settings.llm_mode == "live":
            meter = Meter(
                open_live_ledger(),
                mode="live",
                run_id=uuid.uuid4().hex,
                role="specialist",
                purpose=lambda: recorder.live_purpose(reason),
            )
        client = get_client(settings, meter)
    except ValueError as exc:
        parser.error(str(exc))
    if isinstance(client, MockAnthropic):
        client = offline_client(client)
    # note: mock numbers are made up, so they stay out of the committed results
    folder = RESULTS_DIR if settings.llm_mode == "live" else DATA_DIR / "week1_structured_mock"
    try:
        report = run_experiment(args.runs, client, recorder)
    except (APIError, BudgetExceeded, RuntimeError) as exc:
        print(f"Stopped after {len(recorder.records)} requests: {exc}", file=sys.stderr)
        return 1
    finally:
        if recorder.records:
            calls = TypeAdapter(list[CallRecord]).dump_json(recorder.records, indent=2)
            _save(folder / "calls.json", calls)
    _save(folder / "runs.json", report.model_dump_json(indent=2).encode())
    _print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
