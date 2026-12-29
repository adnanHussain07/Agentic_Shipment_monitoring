"""The only place that taints a run. It can switch the taint on, nothing can switch it off."""

from shipdesk_core.policy import has_text, is_untrusted
from shipdesk_core.schemas import ExceptionEvent
from shipdesk_core.tools import ToolOutcome


def keep_taint(before: bool, now: bool) -> bool:
    """How the graph merges the flag. A node that returns False changes nothing."""
    return before or now


class Taint:
    """What the model has read in this run. Called when a text goes into the messages."""

    def __init__(self) -> None:
        self._on = False

    def __bool__(self) -> bool:
        return self._on

    def event_sent(self, event: ExceptionEvent) -> None:
        self._on = self._on or has_text(event.raw_payload.notes)

    def result_sent(self, outcome: ToolOutcome) -> None:
        self._on = self._on or is_untrusted(outcome)
