"""How much time lookups side by side save. No model is asked, so it costs nothing."""

import statistics
import time
from collections import Counter
from collections.abc import Callable
from functools import partial
from typing import Final

from shipdesk_core.metering import LIVE_LOG, CallRecord
from shipdesk_core.settings import Settings
from shipdesk_core.strict import SUBMIT_TOOL

from app.concurrency import run_parallel
from app.tools.mcp_client import McpTools
from scripts.bench_cost import FOLDER, table

ROUNDS: Final = 15
# note: made up. our tools read a file, a real carrier API is far slower
CARRIER_SECONDS: Final = 0.2
SIZES: Final = (2, 4)


def median_ms(work: Callable[[], object]) -> float:
    times = []
    for _ in range(ROUNDS):
        started = time.perf_counter()
        work()
        times.append((time.perf_counter() - started) * 1000)
    return statistics.median(times)


def lookups_per_reply() -> Counter[int]:
    """From the log of live requests: how often did the model ask for several lookups at once?"""
    lines = LIVE_LOG.read_text(encoding="utf-8").splitlines()
    found: Counter[int] = Counter()
    for call in map(CallRecord.model_validate_json, lines):
        lookups = sum(name != SUBMIT_TOOL["name"] for name in call.tools_called)
        if call.step == "triage turn" and lookups:
            found[lookups] += 1
    return found


def main() -> int:
    tools = McpTools(Settings(checkpointer_backend="memory", mcp_transport="stdio"))

    def lookup(number: int, wait: float) -> object:
        time.sleep(wait)
        return tools.lookup("get_shipment_history", {"shipment_id": f"SH-000{number + 1}"})

    rows = []
    try:
        lookup(0, 0)
        for wait, name in ((0.0, "Our tools over MCP"), (CARRIER_SECONDS, "Plus 200 ms per call")):
            for size in SIZES:

                def turn(at_once: int, size: int = size, wait: float = wait) -> object:
                    return run_parallel(lambda i: lookup(i, wait), range(size), at_once)

                one, side = median_ms(partial(turn, 1)), median_ms(partial(turn, size))
                saved = f"{1 - side / one:.0%}"
                rows.append([name, size, f"{one:.1f} ms", f"{side:.1f} ms", saved])
    finally:
        tools.close()
    replies = lookups_per_reply()
    several = sum(count for size, count in replies.items() if size > 1)
    text = "\n".join(
        [
            *table(["Lookups", "At once", "One by one", "Side by side", "Saved"], rows),
            "",
            f"Median of {ROUNDS} rounds. The 200 ms are made up, to show a slow carrier API.",
            "",
            f"In our live runs the model asked for more than one lookup in {several} of "
            f"{sum(replies.values())} replies with lookups.",
        ]
    )
    print(text)
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / "latency.md").write_text(text + "\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
