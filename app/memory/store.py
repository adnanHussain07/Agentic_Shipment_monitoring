"""Verdicts from earlier runs. They are hints, so nothing in the code decides on them."""

from collections.abc import Sequence
from typing import Final, Protocol

from shipdesk_core.schemas import ExceptionEvent

from app.graph.state import PriorVerdict

LIMIT: Final = 5

ADVICE: Final = """Verdicts from earlier runs on this shipment or this event code. They are hints \
only and may not fit this case. An earlier false positive does not make this event one. Judge this \
event on what the lookups return now, and cite those facts as evidence, not these verdicts."""


class VerdictSource(Protocol):
    def prior_verdicts(self, event: ExceptionEvent, limit: int) -> list[PriorVerdict]: ...
    def needed_review(self, shipment_id: str) -> bool: ...


def recall(source: VerdictSource, event: ExceptionEvent) -> list[PriorVerdict]:
    return source.prior_verdicts(event, LIMIT)


def as_prompt(verdicts: Sequence[PriorVerdict]) -> str:
    if not verdicts:
        return ""
    return "\n".join([ADVICE, *(v.model_dump_json() for v in verdicts)])
