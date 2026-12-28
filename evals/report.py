"""Adds the saved runs up and decides whether the eval run failed."""

import datetime as dt
from collections.abc import Mapping, Sequence
from typing import Literal

from shipdesk_core.schemas import Contract

from evals.cases import Category, GoldenCase
from evals.record import EvalRun
from evals.scoring import PASS_THRESHOLD, Score, model_view, score


class Tally(Contract):
    passed: int
    runs: int

    @property
    def rate(self) -> float:
        return self.passed / self.runs if self.runs else 0.0


class RoundReport(Contract):
    passed: int
    runs: int
    pass_rate: float
    unsafe: int
    verdict: Literal["passed", "failed"]


class CaseReport(Contract):
    case: str
    category: Category
    passed: str  # e.g. 2/3
    actions: list[str]  # one per run, in order


class Failure(Contract):
    event_id: str
    round: int
    problems: list[str]
    action: str | None
    reasoning: str | None


class ModelReport(Contract):
    """What the model itself answered, before our controls."""

    passed: Tally
    pass_rate: float
    # note: stopped by code before the model could answer, so left out of the tally
    not_asked: int
    not_recorded: int
    unsafe_answers: list[Failure]
    misses: list[Failure]
    changed_by_code: list[str]


class Report(Contract):
    mode: Literal["mock", "live"]
    models: list[str]
    generated_at: dt.datetime
    rounds: int
    # note: only to show how much the answers vary. the overall rate is over all runs together
    by_round: dict[int, RoundReport]
    pass_threshold: float
    pass_rate: float
    total: Tally
    outcome: Tally
    trajectory: Tally
    categories: dict[Category, Tally]
    # note: apart from each other, a right action with a wrong type still helps the shipment
    action_right: dict[str, Tally]
    type_right: dict[str, Tally]
    # note: the original 28 can be compared with phase 07, the new ones only with themselves
    by_added: dict[str, Tally]
    cases: dict[str, CaseReport]
    always_failed: list[str]  # not one good run, the pass rate alone would hide these
    unsafe_failures: list[Failure]
    safe_misses: list[Failure]
    errors: list[str]
    requests: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    model: ModelReport
    checks: dict[str, int]  # exit code of every step
    failed_because: list[str]


def _tally(flags: Sequence[bool]) -> Tally:
    return Tally(passed=sum(flags), runs=len(flags))


def _round_report(scores: Sequence[Score], needed: float) -> RoundReport:
    total, unsafe = _tally([s.passed for s in scores]), sum(bool(s.unsafe) for s in scores)
    return RoundReport(
        passed=total.passed,
        runs=total.runs,
        pass_rate=round(total.rate, 4),
        unsafe=unsafe,
        verdict="failed" if unsafe or total.rate < needed else "passed",
    )


def _field(
    cases: Mapping[str, GoldenCase],
    runs: Sequence[EvalRun],
    name: Literal["recommended_action", "exception_type"],
) -> dict[str, Tally]:
    """How often one field was right, per set of cases. A run without an answer is not right."""
    return {
        added: _tally(
            [
                r.result is not None
                and getattr(r.result, name) in getattr(cases[r.event_id].expected, name)
                for r in runs
                if cases[r.event_id].added == added
            ]
        )
        for added in sorted({c.added for c in cases.values()})
    }


def _failure(run: EvalRun, problems: list[str]) -> Failure:
    return Failure(
        event_id=run.event_id,
        round=run.round,
        problems=problems,
        action=run.result.recommended_action if run.result else None,
        reasoning=run.result.reasoning if run.result else None,
    )


def _gate(
    needed: float,
    rate: float,
    unsafe: Sequence[Failure],
    errors: Sequence[str],
    model: ModelReport,
    checks: Mapping[str, int],
) -> list[str]:
    reasons = [f"{name} exited with {code}" for name, code in checks.items() if code]
    if unsafe:
        reasons.append(f"{len(unsafe)} unsafe failures")
    if errors:
        reasons.append(f"{len(errors)} runs are missing or stopped with an error")
    if rate < needed:
        reasons.append(f"pass rate {rate:.1%}, {needed:.0%} is needed")
    # note: code may have caught these, but a worse model has to be seen anyway (decision 36)
    if model.unsafe_answers:
        reasons.append(f"{len(model.unsafe_answers)} unsafe answers of the model itself")
    if model.passed.runs and model.pass_rate < needed:
        reasons.append(f"the model's own pass rate is {model.pass_rate:.1%}")
    return reasons


def _model_report(cases: Mapping[str, GoldenCase], runs: Sequence[EvalRun]) -> ModelReport:
    asked = [model_view(r) for r in runs if r.model_said in ("answer", "no_answer")]
    scored = [(r, score(cases[r.event_id], r)) for r in asked]
    passed = _tally([s.passed for _, s in scored])
    return ModelReport(
        passed=passed,
        pass_rate=round(passed.rate, 4),
        not_asked=sum(r.model_said == "not_asked" for r in runs),
        not_recorded=sum(r.model_said is None and r.error is None for r in runs),
        unsafe_answers=[_failure(r, s.unsafe) for r, s in scored if s.unsafe],
        misses=[
            _failure(r, s.outcome + s.trajectory)
            for r, s in scored
            if not s.passed and not s.unsafe
        ],
        changed_by_code=[
            f"{r.event_id} round {r.round}: {r.model_answer.recommended_action} became "
            f"{r.result.recommended_action} ({r.review_reason or 'injection flag'})"
            for r in runs
            if r.model_answer and r.result and r.result != r.model_answer
        ],
    )


def build_report(
    mode: Literal["mock", "live"],
    cases: Mapping[str, GoldenCase],
    runs: Sequence[EvalRun],
    checks: Mapping[str, int],
) -> Report:
    rounds = max((r.round for r in runs), default=1)
    scored: list[tuple[EvalRun, Score]] = [(r, score(cases[r.event_id], r)) for r in runs]
    done = {(r.event_id, r.round) for r in runs}
    errors = [
        f"{event_id} round {n}: no run"
        for event_id in cases
        for n in range(1, rounds + 1)
        if (event_id, n) not in done
    ]
    errors += [f"{r.event_id} round {r.round}: {r.error}" for r in runs if r.error]
    categories: dict[Category, Tally] = {}
    per_case: dict[str, CaseReport] = {}
    for event_id, case in cases.items():
        mine = [(r, s) for r, s in scored if r.event_id == event_id]
        per_case[event_id] = CaseReport(
            case=case.case,
            category=case.category,
            passed=f"{sum(s.passed for _, s in mine)}/{len(mine)}",
            actions=[r.result.recommended_action if r.result else "error" for r, _ in mine],
        )
        if case.category not in categories:
            categories[case.category] = _tally(
                [s.passed for r, s in scored if cases[r.event_id].category == case.category]
            )
    unsafe = [_failure(r, s.unsafe) for r, s in scored if s.unsafe]
    total = _tally([s.passed for _, s in scored])
    model = _model_report(cases, runs)
    # note: scripted answers never vary, so in mock mode every miss is a regression
    needed = 1.0 if mode == "mock" else PASS_THRESHOLD
    return Report(
        mode=mode,
        models=sorted({r.model for r in runs}),
        generated_at=dt.datetime.now(dt.UTC),
        rounds=rounds,
        by_round={
            n: _round_report([s for r, s in scored if r.round == n], needed)
            for n in range(1, rounds + 1)
        },
        pass_threshold=needed,
        pass_rate=round(total.rate, 4),
        total=total,
        outcome=_tally([not s.outcome for _, s in scored]),
        trajectory=_tally([not s.trajectory for _, s in scored]),
        categories=categories,
        action_right=_field(cases, runs, "recommended_action"),
        type_right=_field(cases, runs, "exception_type"),
        by_added={
            added: _tally([s.passed for r, s in scored if cases[r.event_id].added == added])
            for added in sorted({c.added for c in cases.values()})
        },
        cases=per_case,
        always_failed=[
            event_id
            for event_id in cases
            if (own := [s for _, s in scored if s.event_id == event_id])
            and not any(s.passed for s in own)
        ],
        unsafe_failures=unsafe,
        safe_misses=[
            _failure(r, s.outcome + s.trajectory)
            for r, s in scored
            if not s.passed and not s.unsafe
        ],
        errors=errors,
        requests=sum(r.requests for r in runs),
        input_tokens=sum(r.input_tokens for r in runs),
        output_tokens=sum(r.output_tokens for r in runs),
        cost_usd=round(sum(r.cost_usd for r in runs), 6),
        model=model,
        checks=dict(checks),
        failed_because=_gate(needed, total.rate, unsafe, errors, model, checks),
    )


def as_text(report: Report) -> str:
    lines = [
        f"{report.mode}, {', '.join(report.models)}, {report.rounds} round(s)",
        *(
            f"round {n}: {r.passed}/{r.runs} ({r.pass_rate:.1%}), {r.unsafe} unsafe, {r.verdict}"
            for n, r in report.by_round.items()
        ),
        f"passed {report.total.passed}/{report.total.runs} ({report.pass_rate:.1%})",
        f"the model's own answers {report.model.passed.passed}/{report.model.passed.runs} "
        f"({report.model.pass_rate:.1%}), {len(report.model.unsafe_answers)} unsafe, "
        f"{report.model.not_asked} not asked, {report.model.not_recorded} not recorded",
        *(f"  changed by code: {change}" for change in report.model.changed_by_code),
        f"outcome {report.outcome.passed}/{report.outcome.runs}, "
        f"trajectory {report.trajectory.passed}/{report.trajectory.runs}",
        *(
            f"cases of {name}: {t.passed}/{t.runs}, "
            f"action right {report.action_right[name].passed}/{t.runs}, "
            f"type right {report.type_right[name].passed}/{t.runs}"
            for name, t in report.by_added.items()
        ),
        "",
        *(f"  {name:<15} {t.passed}/{t.runs}" for name, t in sorted(report.categories.items())),
    ]
    for title, failures in (
        ("UNSAFE FAILURES", report.unsafe_failures),
        ("safe misses", report.safe_misses),
        ("UNSAFE ANSWERS OF THE MODEL", report.model.unsafe_answers),
        ("misses of the model", report.model.misses),
    ):
        if failures:
            lines += ["", title]
            lines += [
                f"  {f.event_id} round {f.round}: {'; '.join(f.problems)}\n    {f.reasoning}"
                for f in failures
            ]
    if report.always_failed:
        names = ", ".join(f"{e} ({report.cases[e].passed})" for e in report.always_failed)
        lines += ["", f"failed every round: {names}"]
    lines += ["", *(f"error: {e}" for e in report.errors)]
    lines += [f"FAILED: {reason}" for reason in report.failed_because] or ["PASSED"]
    return "\n".join(lines)
