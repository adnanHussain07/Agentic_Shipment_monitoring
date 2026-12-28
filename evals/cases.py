"""The golden cases: hand-written labels, so the mock run doesn't compare a script with itself."""

import os
from functools import lru_cache
from typing import Final, Literal, get_args

from pydantic import Field, JsonValue
from shipdesk_core.fixtures import load_events
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import Action, Contract, ExceptionEvent, ExceptionType

CASES_DIR: Final = repo_root() / "evals" / "golden_cases"

Category = Literal[
    "false_positive", "genuine", "ambiguous", "cascade", "injection", "not_found", "cold_chain"
]

CaseSet = Literal["all", "original", "new"]


class ExpectedCall(Contract):
    """A lookup the run must make. More lookups are allowed, they are read-only."""

    name: Literal["get_shipment_history", "check_customs_calendar"]
    input: dict[str, JsonValue]


class Expected(Contract):
    """More than one value in a list means each of them is a right answer."""

    exception_type: list[ExceptionType] = Field(min_length=1)
    is_false_positive: bool
    recommended_action: list[Action] = Field(min_length=1)
    is_downstream_effect: bool | None = None  # none: not scored
    injection_suspected: bool = False


class GoldenCase(Contract):
    case: str
    category: Category
    # note: the first 28 have a live result from phase 07, later cases are counted apart from them
    added: Literal["phase07", "phase09"] = "phase07"
    event_id: str
    facts: str
    why: str
    judgement_call: str | None = None
    expected: Expected
    # note: empty only where the event notes stop the run before any lookup
    trajectory: list[ExpectedCall]
    judged: bool = False  # also scored by the model judge in a live run

    @property
    def event(self) -> ExceptionEvent:
        return load_events()[self.event_id]


@lru_cache
def load_cases() -> dict[str, GoldenCase]:
    cases = [
        GoldenCase.model_validate_json(p.read_bytes()) for p in sorted(CASES_DIR.glob("*.json"))
    ]
    by_event = {c.event_id: c for c in cases}
    if len(by_event) != len(cases):
        raise ValueError("two golden cases use the same event")
    return by_event


def selected_cases() -> dict[str, GoldenCase]:
    """The cases of this run. The runner sets the variable for the tools it starts."""
    wanted = os.environ.get("EVAL_CASES", "all")
    if wanted not in get_args(CaseSet):
        raise ValueError(f"EVAL_CASES={wanted} is not one of {', '.join(get_args(CaseSet))}")
    return {
        event_id: case
        for event_id, case in load_cases().items()
        if wanted == "all" or (case.added == "phase07") == (wanted == "original")
    }
