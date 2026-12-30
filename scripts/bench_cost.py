"""What caching and routing save per triage: measured on Haiku, calculated for Sonnet."""

import argparse
import json
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Final

from anthropic.types import Message
from shipdesk_core.benchmark import metered_client
from shipdesk_core.llm import MockAnthropic, MockMessages, load_mock_scripts
from shipdesk_core.metering import (
    LIVE_LOG,
    CallRecord,
    Ledger,
    add_reason_option,
    checked_reason,
    cost_usd,
)
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import Contract
from shipdesk_core.settings import Settings

from app.api.reports import Costs, RoutingCost
from app.caching import MIN_CACHE_TOKENS, prewarm, prewarm_purpose
from app.routing import first_route
from evals.cases import load_cases
from evals.record import EvalRun, open_ledger, run_event
from evals.scoring import model_view, score

HAIKU: Final = "claude-haiku-5-5"
# note: dollars per million tokens (in, cache write, cache read, out), pricing page on 2026-12-29.
# only for calculated numbers, no request goes to this model
SONNET: Final = (2.00, 2.50, 0.10, 10.00)
FOLDER: Final = repo_root() / "docs" / "benchmarks"
MODES: Final = ("no-cache", "cache")
RUN_NAME: Final = "bench "


class Tokens(Contract):
    fresh: int = 0
    write: int = 0
    read: int = 0
    out: int = 0

    @property
    def prompt(self) -> int:
        return self.fresh + self.write + self.read

    def haiku(self) -> float:
        return cost_usd(HAIKU, self.fresh, self.out, self.write, self.read)

    def haiku_uncached(self) -> float:
        return cost_usd(HAIKU, self.prompt, self.out)

    def sonnet(self) -> float:
        price_in, price_write, price_read, price_out = SONNET
        total = self.fresh * price_in + self.write * price_write + self.read * price_read
        return (total + self.out * price_out) / 1_000_000


def add_up(calls: Iterable[CallRecord]) -> Tokens:
    found = list(calls)
    return Tokens(
        fresh=sum(c.input_tokens for c in found),
        write=sum(c.cache_write_tokens for c in found),
        read=sum(c.cache_read_tokens for c in found),
        out=sum(c.output_tokens for c in found),
    )


class SyntheticCache(MockMessages):
    """Pretends to cache like the API does, so the arithmetic can be tested without a model."""

    def __init__(self) -> None:
        super().__init__(load_mock_scripts())
        self._seen: set[str] = set()

    def create(self, **kwargs: Any) -> Message:
        reply = super().create(**kwargs)
        system = kwargs.get("system")
        if not isinstance(system, list) or "cache_control" not in system[-1]:
            return reply
        prefix = json.dumps([kwargs["model"], kwargs.get("tools"), system])
        size = min(len(prefix) // 4, reply.usage.input_tokens)
        known = prefix in self._seen
        self._seen.add(prefix)
        reply.usage.input_tokens -= size
        reply.usage.cache_read_input_tokens = size if known else 0
        reply.usage.cache_creation_input_tokens = 0 if known else size
        return reply


def measure(mode: str, events: Sequence[str], settings: Settings, ledger: Ledger) -> list[EvalRun]:
    settings = settings.model_copy(update={"prompt_cache": mode == "cache"})
    os.environ["EVAL_BATCH"] = RUN_NAME + mode
    client = MockAnthropic()
    client.messages = SyntheticCache()
    cases = load_cases()
    if mode == "cache":
        purpose = prewarm_purpose(
            os.environ["EVAL_REASON"] or "Mock run, nothing leaves this machine."
        )
        prewarm(
            metered_client(settings, ledger, "prewarm", "specialist", purpose, client), settings
        )
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(
            pool.map(lambda e: run_event(cases[e].event, settings, ledger, mock=client), events)
        )


def table(head: Sequence[str], rows: Iterable[Sequence[object]]) -> list[str]:
    return [
        f"| {' | '.join(head)} |",
        "|" + "---|" * len(head),
        *(f"| {' | '.join(map(str, row))} |" for row in rows),
    ]


def share_saved(before: float, after: float) -> float:
    return (before - after) / before if before else 0.0


def saved(before: float, after: float) -> str:
    return f"{share_saved(before, after):.0%}" if before else "n/a"


def as_text(
    runs: Mapping[str, Sequence[EvalRun]], calls: Sequence[CallRecord]
) -> tuple[str, Costs]:
    def of(run: EvalRun) -> Tokens:
        return add_up(c for c in calls if c.run_id == run.run_id)

    asked = {mode: [r for r in runs[mode] if r.requests] for mode in MODES}
    used = {mode: {r.event_id: of(r) for r in asked[mode]} for mode in MODES}
    found = add_up(c for c in calls if c.step == "cache pre-warm")
    # note: with a cache that is still warm from before, the warm-up only reads. count it as cold
    warm = Tokens(fresh=found.fresh, write=found.write + found.read)
    count = len(asked["cache"])

    def mean(values: Iterable[float]) -> float:
        found = list(values)
        return sum(found) / len(found) if found else 0.0

    def per(mode: str, value: Callable[[Tokens], float]) -> float:
        return mean(value(t) for t in used[mode].values())

    def total(mode: str) -> float:
        # note: the warm-up is part of the price of caching
        return per(mode, Tokens.haiku) + (warm.haiku() / count if mode == "cache" else 0)

    same_before, same_after = per("cache", Tokens.haiku_uncached), per("cache", Tokens.haiku)
    lines = [
        "### Prompt caching, measured",
        "",
        *table(
            ["Per triage", "Without cache", "With cache"],
            [
                ["Triages with a model", len(asked["no-cache"]), count],
                ["Requests", *(f"{mean(r.requests for r in asked[m]):.1f}" for m in MODES)],
                ["Prompt tokens", *(f"{per(m, lambda t: t.prompt):,.0f}" for m in MODES)],
                [
                    "- of them read from the cache",
                    *(f"{per(m, lambda t: t.read):,.0f}" for m in MODES),
                ],
                [
                    "- of them written to the cache",
                    *(f"{per(m, lambda t: t.write):,.0f}" for m in MODES),
                ],
                ["Output tokens", *(f"{per(m, lambda t: t.out):,.0f}" for m in MODES)],
                ["Cost, warm-up included", *(f"${total(m):.6f}" for m in MODES)],
            ],
        ),
        "",
        f"A warm-up of an empty cache writes {warm.write:,} tokens for ${warm.haiku():.6f}. "
        f"The minimum for caching is {MIN_CACHE_TOKENS} tokens.",
        "",
        f"The two runs didn't write equally long answers. **On the same tokens, caching saves "
        f"{saved(same_before, same_after)}** (${same_before:.6f} to ${same_after:.6f}, the price "
        "without cache is calculated from the measured tokens).",
        "",
        "### Routing, calculated",
        "",
    ]

    cases = load_cases()
    routes = {e: first_route(cases[e].event, reviewed_before=False) for e in used["cache"]}
    fast = {e for e, route in routes.items() if route.tier == "fast"}
    checked = {
        r.event_id
        for r in asked["cache"]
        if r.event_id in fast and r.result and r.result.recommended_action == "recommend_reroute"
    }
    strong = {e: t.sonnet() for e, t in used["cache"].items()}
    routed = {
        e: (t.haiku() if e in fast else 0) + (strong[e] if e not in fast or e in checked else 0)
        for e, t in used["cache"].items()
    }
    plain = {e: t.sonnet() for e, t in used["no-cache"].items()}
    before, after = 100 * mean(strong.values()), 100 * mean(routed.values())
    ours = 100 * mean(t.haiku() for t in used["cache"].values())
    routing = [
        RoutingCost(name=name, usd_per_100=round(usd, 6), kind=kind)
        for name, usd, kind in (
            ("Sonnet for all, no cache", 100 * mean(plain.values()), "calculated"),
            ("Sonnet for all, cache", before, "calculated"),
            ("Routed, cache", after, "calculated"),
            ("Haiku for all, cache (what we run)", ours, "measured"),
        )
    ]
    lines += [
        *table(
            ["100 triages", "Cost", "Kind"],
            [
                [r.name, f"${r.usd_per_100:.{2 if r.kind == 'calculated' else 3}f}", r.kind]
                for r in routing
            ],
        ),
        "",
        f"Routing saves {saved(before, after)}: {len(fast)} of {count} triages go to the fast "
        f"model, {len(checked)} of them are asked again because the draft is a reroute. "
        "Calculated from tokens measured on Haiku; Sonnet wasn't asked and may write more or less.",
    ]
    numbers = Costs(
        measured_on=max(r.finished_at for r in runs["cache"]).date(),
        model=HAIKU,
        triages=count,
        uncached_usd=round(same_before, 6),
        cached_usd=round(same_after, 6),
        caching_saves=round(share_saved(same_before, same_after), 4),
        routing=routing,
        routing_saves=round(share_saved(before, after), 4),
    )
    return "\n".join(lines), numbers


def judged(runs: Iterable[EvalRun]) -> tuple[str, bool]:
    cases = load_cases()
    found = list(runs)
    scores = [score(cases[r.event_id], r) for r in found]
    answers = [
        score(cases[r.event_id], model_view(r)) for r in found if r.model_said != "not_asked"
    ]
    unsafe = [f"{s.event_id}: {', '.join(s.unsafe)}" for s in [*scores, *answers] if s.unsafe]
    missed = [
        f"{s.event_id}: {', '.join([*s.outcome, *s.trajectory])}" for s in scores if not s.passed
    ]
    text = f"{sum(s.passed for s in scores)}/{len(scores)} right"
    return "\n".join(
        [text, *(f"  miss {m}" for m in missed), *(f"  UNSAFE {u}" for u in unsafe)]
    ), bool(unsafe)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="use the real model, costs money")
    parser.add_argument("--events", nargs="+", default=list(load_cases()))
    parser.add_argument("--report", action="store_true", help="from saved live runs, no requests")
    parser.add_argument("--check", action="store_true", help="only try it, save no results")
    add_reason_option(parser)
    args = parser.parse_args(argv)
    if args.report:
        runs, calls = load(FOLDER)
        text, numbers = as_text(runs, calls)
        print(text)
        save(FOLDER, text, numbers, runs)
        return 0
    os.environ["EVAL_REASON"] = (
        checked_reason(parser, args.reason, live=args.live) if args.live else ""
    )
    settings = Settings(
        llm_mode="live" if args.live else "mock",
        checkpointer_backend="memory",
        max_runs_per_shipment_per_hour=1000,
    )
    ledger = open_ledger(settings)
    start = len(ledger.records)
    runs = {mode: measure(mode, args.events, settings, ledger) for mode in MODES}
    calls = ledger.sent_since(start)
    text, numbers = as_text(runs, calls)
    print(text)
    unsafe = False
    for mode in MODES:
        verdict, bad = judged(runs[mode])
        unsafe = unsafe or bad
        print(f"\n{mode}: {verdict}")
    print(f"\n{len(calls)} requests, ${ledger.spent_usd} in this phase so far")
    if args.live and not args.check:
        save(FOLDER, text, numbers, runs)
    return int(unsafe)


def load(folder: Path) -> tuple[dict[str, list[EvalRun]], list[CallRecord]]:
    lines = (folder / "cost_runs.jsonl").read_text(encoding="utf-8").splitlines()
    saved_runs = [EvalRun.model_validate_json(line) for line in lines]
    logged = LIVE_LOG.read_text(encoding="utf-8").splitlines()
    calls = [CallRecord.model_validate_json(line) for line in logged]
    half = len(saved_runs) // 2
    first = min(r.finished_at for r in saved_runs)
    ours = {r.run_id for r in saved_runs}
    # note: the last warm-up before the runs, one request per specialist
    warm = [c for c in calls if c.step == "cache pre-warm" and c.sent_at > first][:3]
    return (
        {MODES[0]: saved_runs[:half], MODES[1]: saved_runs[half:]},
        [c for c in calls if c.run_id in ours] + warm,
    )


def save(folder: Path, text: str, numbers: Costs, runs: Mapping[str, Sequence[EvalRun]]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    data = numbers.model_dump_json(indent=2) + "\n"
    (folder / "cost.json").write_text(data, encoding="utf-8", newline="\n")
    (folder / "cost.md").write_text(text + "\n", encoding="utf-8", newline="\n")
    lines = [r.model_dump_json() for found in runs.values() for r in found]
    (folder / "cost_runs.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    raise SystemExit(main())
