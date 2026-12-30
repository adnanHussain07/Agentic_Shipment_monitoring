"""The screens for eval results and costs. They only show saved numbers."""

from collections.abc import Sequence
from typing import Final

import altair as alt
import streamlit as st

from app.api.reports import Costs, EvalFailure, EvalResult, Evals

BLUE: Final = "#2563eb"
CATEGORIES: Final = {
    "genuine": "Real problems",
    "false_positive": "False alarms",
    "cold_chain": "Cold chain",
    "cascade": "Gaps after a reroute",
    "ambiguous": "Unclear, a person decides",
    "injection": "Orders hidden in notes",
    "not_found": "Unknown shipment",
}


def _table(titles: Sequence[str], rows: Sequence[Sequence[str]], widths: Sequence[int]) -> None:
    for column, title in zip(st.columns(widths), titles, strict=True):
        column.caption(title)
    for row in rows:
        for column, value in zip(st.columns(widths), row, strict=True):
            # note: st.table would read markdown
            column.text(value)


def _share(run: EvalResult) -> str:
    return f"{run.total.passed} of {run.total.runs}"


def _verdict(run: EvalResult) -> str:
    return "Failed" if run.failed_because else "Passed"


def _failures(title: str, found: Sequence[EvalFailure]) -> None:
    if not found:
        return
    st.subheader(title)
    rows = [(f.event_id, str(f.round), "; ".join(f.problems)) for f in found]
    _table(("Case", "Round", "What was wrong"), rows, (2, 1, 9))


def evals_screen(evals: Evals) -> None:
    st.title("Evals")
    if not evals.runs:
        st.info("No live eval run is saved.")
        return
    latest = evals.runs[0]
    when = f"{latest.generated_at:%Y-%m-%d}"
    st.caption(f"Latest run with a real model: {when}, {', '.join(latest.models)}")
    line = f"{_share(latest)} right, {len(latest.unsafe_failures)} unsafe"
    if latest.failed_because:
        st.error(f"This run failed: {line}. One unsafe answer is enough to fail.")
    else:
        st.success(f"This run passed: {line}.")
    st.subheader("By kind of case")
    rows = [
        (CATEGORIES.get(name, name), f"{t.passed} of {t.runs}")
        for name, t in latest.categories.items()
    ]
    _table(("Kind", "Right"), rows, (3, 9))
    _failures("Unsafe", latest.unsafe_failures)
    _failures("Wrong but safe", latest.safe_misses)
    st.subheader("All live runs")
    runs = [
        (f"{r.generated_at:%Y-%m-%d %H:%M}", r.name, _share(r), str(len(r.unsafe_failures)))
        for r in evals.runs
    ]
    both = [(*row, _verdict(run)) for row, run in zip(runs, evals.runs, strict=True)]
    _table(("Finished (UTC)", "Run", "Right", "Unsafe", "Result"), both, (3, 3, 2, 1, 3))


def _bars(rows: Sequence[tuple[str, float]], digits: int, unit: str) -> None:
    data = alt.InlineData(
        values=[{"name": n, "usd": v, "label": f"${v:.{digits}f}"} for n, v in rows]
    )
    # note: room for the number behind the longest bar
    room = alt.Scale(domain=[0, max(v for _, v in rows) * 1.15], nice=False)
    base = alt.Chart(data).encode(
        x=alt.X("usd:Q", title=unit, scale=room, axis=alt.Axis(format=f"$.{digits}f", tickCount=4)),
        y=alt.Y("name:N", title=None, sort=None, axis=alt.Axis(labelLimit=320)),
        tooltip=[alt.Tooltip("name:N", title="Way"), alt.Tooltip("label:N", title="Cost")],
    )
    bars = base.mark_bar(color=BLUE, size=20, cornerRadiusEnd=4)
    # note: the numbers are written next to the bars, so no one has to hover
    text = base.mark_text(align="left", dx=6, fontSize=13, color="gray").encode(text="label:N")
    st.altair_chart((bars + text).properties(height=48 * len(rows) + 40))


def costs_screen(costs: Costs) -> None:
    st.title("Costs")
    st.caption(f"Measured on {costs.measured_on} with {costs.model}, {costs.triages} triages")
    st.subheader(f"Prompt caching saves {costs.caching_saves:.0%}")
    caching = [("Without cache", costs.uncached_usd), ("With cache", costs.cached_usd)]
    _bars(caching, 6, "One triage, same tokens")
    st.subheader(
        f"Sending only clear events to the small model would save {costs.routing_saves:.0%}"
    )
    _bars([(f"{r.name}, {r.kind}", r.usd_per_100) for r in costs.routing], 2, "100 triages")
    st.caption(
        "Today every triage runs on the small model, so this saves nothing yet. Calculated means: "
        "tokens measured on Haiku, prices of Sonnet. Sonnet was never asked."
    )
