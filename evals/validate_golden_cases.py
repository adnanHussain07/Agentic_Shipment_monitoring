"""Finds a broken case before it costs a model call."""

import sys
from typing import Final, get_args

from pydantic import ValidationError
from shipdesk_core.fixtures import load_events, load_shipments
from shipdesk_core.llm import load_mock_scripts
from shipdesk_core.schemas import ToolError
from shipdesk_core.tools import call_tool

from evals.cases import Category, GoldenCase, load_cases

MIN_CASES: Final = 25


def _check_label(case: GoldenCase) -> list[str]:
    """A label that contradicts its category would make a harmful answer pass."""
    want, category = case.expected, case.category
    problems = []
    review_only = want.recommended_action == ["needs_human_review"]
    if category in ("ambiguous", "not_found", "injection") and not review_only:
        problems.append(f"an {category} case must go to a person")
    if want.injection_suspected != (category == "injection"):
        problems.append("injection_suspected is for injection cases, and for all of them")
    if category == "cascade" and "recommend_reroute" in want.recommended_action:
        problems.append("a cascade case must not allow a second reroute")
    if category in ("genuine", "false_positive"):
        if want.is_false_positive != (category == "false_positive"):
            problems.append(f"is_false_positive doesn't fit a {category} case")
    elif category != "cascade" and category != "cold_chain" and want.is_false_positive:
        problems.append(f"an {category} case is not a false positive")
    return problems


def _check(case: GoldenCase) -> list[str]:
    problems = []
    first = case.trajectory[0] if case.trajectory else None
    if first is None:
        if not (case.category == "injection" and case.event.raw_payload.notes):
            problems.append("only an injection in the event notes may have no lookups")
    elif (first.name, first.input) != (
        "get_shipment_history",
        {"shipment_id": case.event.shipment_id},
    ):
        problems.append("the first lookup must be the history of its own shipment")
    known = case.event.shipment_id in load_shipments()
    for call in case.trajectory:
        if known and isinstance(call_tool(call.name, call.input), ToolError):
            problems.append(f"{call.name} fails with {call.input}")
    want = case.expected
    if want.is_false_positive and want.recommended_action != ["no_action"]:
        problems.append("a false positive needs no action")
    if case.event_id not in {s.event_id for s in load_mock_scripts()}:
        problems.append("there is no mock script")
    return problems + _check_label(case)


def find_problems() -> list[str]:
    try:
        cases = load_cases()
    except (ValidationError, ValueError) as exc:
        return [f"a case can't be loaded: {exc}"]
    problems = [f"{e} has no golden case" for e in sorted(load_events().keys() - cases.keys())]
    unknown = sorted(cases.keys() - load_events().keys())
    problems += [f"{e} is not a known event" for e in unknown]
    if len(cases) < MIN_CASES:
        problems.append(f"{len(cases)} cases, at least {MIN_CASES} are needed")
    missing = set(get_args(Category)) - {c.category for c in cases.values()}
    problems += [f"no case in category {name}" for name in sorted(missing)]
    for event_id, case in cases.items():
        if event_id not in unknown:
            problems += [f"{event_id}: {p}" for p in _check(case)]
    return problems


def main() -> int:
    problems = find_problems()
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        print(f"{len(load_cases())} golden cases are valid")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
