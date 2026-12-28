"""Writes docs/LIVE_CALLS.md from the request log and compares it with the spend log."""

import argparse
import datetime as dt
import re
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict
from shipdesk_core import metering
from shipdesk_core.paths import repo_root

DOCS: Final = repo_root() / "docs"
OUT: Final = DOCS / "LIVE_CALLS.md"
SPEND_LOG: Final = DOCS / "PROGRESS.md"
UNKNOWN: Final = "not recorded"


class Totals(BaseModel):
    model_config = ConfigDict(extra="ignore")
    requests: int | None = None
    input_tokens: int | None = None
    cache_write_tokens: int | None = None
    cache_read_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None

    @property
    def tokens_in(self) -> int | None:
        if self.input_tokens is None:
            return None
        return self.input_tokens + (self.cache_write_tokens or 0) + (self.cache_read_tokens or 0)


class Row(Totals):
    """One request. Everything can be missing, the first phases saved less."""

    phase: str
    run_name: str
    run_reason: str | None = None
    date: str | None = None
    sent_at: dt.datetime | None = None
    provider: str
    model: str | None = None
    login: str | None = None
    case: str | None = None
    round: int | None = None
    step: str | None = None
    turn: int | None = None
    result: str | None = None
    status: int | None = None
    reason: str | None = None
    # note: totals of a session or run whose requests have no numbers of their own
    session: Totals | None = None
    # note: phase 01 only saved the cost of the whole run
    run_cost_usd: float | None = None
    source: str | None = None

    @property
    def paid(self) -> bool:
        return self.provider == "anthropic" and self.login == "api_key"


def read_rows() -> list[Row]:
    folder = metering.LIVE_LOG.parent
    rows: list[Row] = []
    if (folder / "earlier.jsonl").exists():
        lines = (folder / "earlier.jsonl").read_text(encoding="utf-8").splitlines()
        rows = [Row.model_validate_json(line) for line in lines]
    if metering.LIVE_LOG.exists():
        for line in metering.LIVE_LOG.read_text(encoding="utf-8").splitlines():
            call = metering.CallRecord.model_validate_json(line)
            missing = {"input_tokens", "output_tokens", "cost_usd", "cache_write_tokens"}
            missing |= {"cache_read_tokens"}
            hide = set() if call.tokens_recorded else missing
            rows.append(Row.model_validate(call.model_dump(exclude=hide)))
    return rows


def add_up(rows: Iterable[Row]) -> Totals:
    """A total is only given when every part of it was recorded."""
    sent = [r for r in rows if r.result != "refused"]
    sessions = [r.session for r in sent if r.session]
    # note: a session total already holds its requests
    parts = [*sessions, *(r for r in sent if r.input_tokens is not None)]
    covered = sum(s.requests or 0 for s in sessions)
    without = [r for r in sent if r.input_tokens is None]
    complete = bool(parts) and len(without) <= covered

    def total(get: Callable[[Totals], float | None]) -> float | None:
        values = [get(p) for p in parts]
        known = [v for v in values if v is not None]
        return sum(known) if complete and len(known) == len(values) else None

    def count(get: Callable[[Totals], float | None]) -> int | None:
        value = total(get)
        return None if value is None else int(value)

    for_the_run = [r.run_cost_usd for r in sent if r.run_cost_usd is not None]
    cost = sum(for_the_run) if for_the_run else total(lambda p: p.cost_usd)
    unknown = any(s.requests is None for s in sessions)
    return Totals(
        requests=None if unknown else len(sent),
        input_tokens=count(lambda p: p.tokens_in),
        cache_write_tokens=count(lambda p: p.cache_write_tokens),
        cache_read_tokens=count(lambda p: p.cache_read_tokens),
        output_tokens=count(lambda p: p.output_tokens),
        cost_usd=None if cost is None else round(cost, 6),
    )


# note: the total of a group. input_tokens of an added up total already holds the cached ones
def _tokens_in(total: Totals) -> int | None:
    return total.input_tokens


class Spent(BaseModel):
    requests: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    usd: float = 0.0
    lines: int = 0


Key = tuple[str, bool]


def _number(text: str) -> float:
    found = re.match(r"[\d,.]+", text.strip())
    return float(found.group().replace(",", "").rstrip(".")) if found else 0.0


def read_spend_log(text: str) -> dict[Key, Spent]:
    spent: dict[Key, Spent] = {}
    section = text.split("## Live-spend log", 1)[1].split("\n## ", 1)[0]
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip("| ").split(" | ")]
        if not re.match(r"\| \d{4}-\d\d-\d\d \|", line):
            continue
        entry = spent.setdefault((cells[1], "(API key)" in cells[2]), Spent())
        tokens = [*cells[5].split(" / "), "0"]
        entry.requests += int(_number(cells[4]))
        entry.tokens_in += int(_number(tokens[0]))
        entry.tokens_out += int(_number(tokens[1]))
        entry.usd += _number(cells[6])
        entry.lines += 1
    return spent


def from_rows(rows: Sequence[Row]) -> dict[Key, Spent]:
    spent: dict[Key, Spent] = {}
    for key in dict.fromkeys((r.phase, r.paid) for r in rows):
        runs = _by_run([r for r in rows if (r.phase, r.paid) == key])
        totals = [add_up(run) for run in runs.values()]
        spent[key] = Spent(
            requests=sum(t.requests or 0 for t in totals),
            tokens_in=sum(_tokens_in(t) or 0 for t in totals),
            tokens_out=sum(t.output_tokens or 0 for t in totals),
            usd=sum(t.cost_usd or 0.0 for t in totals),
        )
    return spent


def differences(log: dict[Key, Spent], book: dict[Key, Spent]) -> list[str]:
    found = []
    for key in sorted(log.keys() | book.keys()):
        ours, theirs = log.get(key, Spent()), book.get(key, Spent())
        name = f"Phase {key[0]}, {'API credit' if key[1] else 'no API credit'}"
        for field in ("requests", "tokens_in", "tokens_out"):
            a, b = getattr(ours, field), getattr(theirs, field)
            if a != b:
                found.append(f"{name}: {field} is {a:,} in the log and {b:,} in the spend log")
        # note: the spend log rounds every row to 4 decimals
        if abs(ours.usd - theirs.usd) > 0.00005 * max(theirs.lines, 1) + 1e-9:
            found.append(
                f"{name}: ${ours.usd:.6f} in the log and ${theirs.usd:.4f} in the spend log"
            )
    return found


def _by_run(rows: Iterable[Row]) -> dict[tuple[str, str], list[Row]]:
    runs: dict[tuple[str, str], list[Row]] = {}
    for row in rows:
        runs.setdefault((row.phase, row.run_name), []).append(row)
    return runs


def _show(value: object) -> str:
    if value is None:
        return UNKNOWN
    if isinstance(value, int):
        return f"{value:,}"
    # note: a pipe or a line break would end the table cell
    return str(value).replace("|", "/").replace("\n", " ")


def _usd(value: float | None, digits: int = 6) -> str:
    return UNKNOWN if value is None else f"${value:.{digits}f}"


def _pair(first: int | None, second: int | None) -> str:
    both_missing = first is None and second is None
    return UNKNOWN if both_missing else f"{_show(first)} / {_show(second)}"


def _login(row: Row) -> str:
    return {"api_key": "API key", None: UNKNOWN}.get(row.login, row.login or UNKNOWN)


def _models(run: Sequence[Row]) -> str:
    models = {r.model for r in run}
    return _show(run[0].model) if len(models) == 1 else f"{len(models)} models"


def _table(head: Sequence[str], lines: Iterable[Sequence[str]]) -> list[str]:
    return [
        "| " + " | ".join(head) + " |",
        "|" + "---|" * len(head),
        *("| " + " | ".join(line) + " |" for line in lines),
    ]


def _result(row: Row) -> str:
    if row.result == "failed":
        return f"failed ({row.status or 'no response'})"
    return "refused by the limit" if row.result == "refused" else _show(row.result)


def _request_lines(rows: Sequence[Row]) -> list[list[str]]:
    lines, running = [], 0.0
    for number, row in enumerate(rows, 1):
        running += (row.session.cost_usd if row.session else row.cost_usd) or 0.0
        # note: without a cost of its own, a row can't have a running total either
        known = row.cost_usd is not None or (row.session and row.session.cost_usd is not None)
        when = f"{row.sent_at:%Y-%m-%d %H:%M:%S}" if row.sent_at else f"{row.date}, {UNKNOWN}"
        step = _show(row.step) + (f" {row.turn}" if row.turn else "")
        if len({r.model for r in rows}) > 1:
            step = f"{step}, {_show(row.model)}"
        lines.append(
            [
                str(number),
                when,
                _show(row.case),
                _show(row.round),
                step,
                _pair(row.tokens_in, row.output_tokens),
                _pair(row.cache_write_tokens, row.cache_read_tokens),
                _usd(row.cost_usd),
                _usd(running) if known else UNKNOWN,
                _result(row),
                _show(row.reason),
            ]
        )
    return lines


def render(rows: Sequence[Row], book: dict[Key, Spent]) -> str:
    runs = _by_run(rows)
    problems = differences(from_rows(rows), book)
    phases = []
    for phase in dict.fromkeys(r.phase for r in rows):
        for paid in (True, False):
            chosen = [r for r in rows if r.phase == phase and r.paid is paid]
            if not chosen:
                continue
            totals = [add_up(run) for run in _by_run(chosen).values()]
            unknown = any(t.requests is None for t in totals)
            requests = str(sum(t.requests or 0 for t in totals)) + (" recorded" if unknown else "")
            usd = f"${sum(t.cost_usd or 0.0 for t in totals):.4f}"
            phases.append([phase, "yes" if paid else "no", requests, usd])
    paid_usd = sum(add_up(run).cost_usd or 0.0 for run in runs.values() if run[0].paid)
    summary = []
    for (phase, name), run in runs.items():
        total = add_up(run)
        refused = sum(r.result == "refused" for r in run)
        failed = sum(r.result == "failed" for r in run)
        summary.append(
            [
                phase,
                name,
                _models(run),
                f"{run[0].provider}, {_login(run[0])}",
                _show(total.requests),
                str(failed),
                str(refused),
                _pair(_tokens_in(total), total.output_tokens),
                _usd(total.cost_usd, 4),
                _show(run[0].run_reason),
            ]
        )
    text = [
        "# Live calls",
        "",
        "Every request to a real model: what it cost and why it was sent. Generated by "
        "`uv run poe live-calls`, don't edit it by hand.",
        "",
        "- From Phase 09 on, the code that enforces the limit writes the log "
        "(`docs/live_calls/calls.jsonl`). A request without a reason is not sent.",
        "- The earlier phases (`docs/live_calls/earlier.jsonl`) come from their saved data and the "
        f'spend log. "{UNKNOWN}" means exactly that, nothing was estimated afterwards.',
        "- Costs are calculated from the reported tokens and the prices in "
        "[`PROGRESS.md`](PROGRESS.md), not read from a bill. For runs without API credit they are "
        "the CLI's own estimate.",
        "- Tokens in include the cached ones. No prompts, answers or keys are logged.",
        "",
        "## Per phase",
        "",
        *_table(["Phase", "API credit used", "Requests", "Cost"], phases),
        "",
        f"API credit used so far: **${paid_usd:.4f}**.",
        "",
        "**Compared with the spend log in `PROGRESS.md`:** "
        + ("no differences." if not problems else "")
        + "".join(f"\n- {p}" for p in problems),
        "",
        "## Per run",
        "",
        *_table(
            [
                "Phase", "Run", "Model", "Provider, login", "Requests", "Failed", "Refused",
                "Tokens in / out", "Cost", "Why",
            ],
            summary,
        ),
        "",
        "## Every request",
        "",
        "Times are UTC. The running total is per run.",
    ]  # fmt: skip
    head = [
        "#", "When", "Case", "Round", "Step", "Tokens in / out", "Cache write / read", "Cost",
        "Running total", "Result", "Why it was necessary",
    ]  # fmt: skip
    for (phase, name), run in runs.items():
        text += ["", f"### Phase {phase}: {name}", ""]
        first = run[0]
        text.append(f"{first.provider}, {_login(first)}, {_models(run)}.")
        if first.source:
            text.append(f"Source: {first.source}.")
        if any(r.session for r in run):
            text.append("Tokens and cost are only known per session, see the table above.")
        text += ["", *_table(head, _request_lines(run))]
    return "\n".join(text) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="write nothing, fail if out of date")
    args = parser.parse_args(argv)
    rows = read_rows()
    book = read_spend_log(SPEND_LOG.read_text(encoding="utf-8"))
    problems = differences(from_rows(rows), book)
    text = render(rows, book)
    for problem in problems:
        print(problem, file=sys.stderr)
    if args.check:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current != text:
            print("docs/LIVE_CALLS.md is out of date, run `uv run poe live-calls`", file=sys.stderr)
        return int(bool(problems) or current != text)
    Path(OUT).write_text(text, encoding="utf-8", newline="\n")
    print(f"{len(rows)} lines, {'no' if not problems else len(problems)} differences")
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
