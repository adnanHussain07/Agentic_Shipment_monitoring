"""How much one run and one shipment may use. Every retry gives an injected text another chance."""

import datetime as dt
import json
from collections import Counter
from typing import Final

from shipdesk_core.answers import ReviewReason
from shipdesk_core.schemas import ExceptionEvent
from shipdesk_core.settings import Settings

from app.storage import CaseStore

WINDOW: Final = dt.timedelta(hours=1)


class CallLimits:
    """Counts the tool calls of one run. Asked before a call is made, not after."""

    def __init__(self, settings: Settings) -> None:
        self._max_calls = settings.max_tool_calls
        self._max_tries = settings.max_tries_per_call
        self._calls = 0
        self._failures: Counter[str] = Counter()

    @staticmethod
    def _key(name: str, tool_input: object) -> str:
        return json.dumps([name, tool_input], sort_keys=True, default=str)

    def refuse(self, name: str, tool_input: object) -> tuple[ReviewReason, str] | None:
        if self._calls >= self._max_calls:
            return "tool_call_limit", f"more than {self._max_calls} tool calls in one run"
        if self._failures[self._key(name, tool_input)] >= self._max_tries:
            return "repeated_failure", f"the same lookup already failed {self._max_tries} times"
        self._calls += 1
        return None

    def failed(self, name: str, tool_input: object) -> None:
        self._failures[self._key(name, tool_input)] += 1


def over_run_limit(
    store: CaseStore, event: ExceptionEvent, thread_id: str, settings: Settings
) -> bool:
    """Counts a new run. Continuing one after a crash doesn't come through here."""
    now = dt.datetime.now(dt.UTC)
    # note: written before counting, so two runs starting at once can't both miss each other
    store.add_run(thread_id, event.shipment_id, now)
    recent = store.runs_since(event.shipment_id, now - WINDOW)
    return recent > settings.max_runs_per_shipment_per_hour
