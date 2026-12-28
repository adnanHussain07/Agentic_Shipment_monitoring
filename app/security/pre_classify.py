"""The first node. Text that looks like an instruction goes to a person, no model reads it."""

from typing import Literal

from shipdesk_core.answers import review_result
from shipdesk_core.untrusted import check_event

from app.graph.state import CarrierFinding, TriageState
from app.graph.supervisor import CarrierNode, route_to_carrier
from observability.instrumentation import step_span


def pre_classify(state: TriageState) -> TriageState:
    event = state["event"]
    with step_span("pre_classify") as span:
        rules = check_event(event)
        span.set_attribute("shipdesk.injection.found", bool(rules))
        if not rules:
            return {}
        span.set_attribute("shipdesk.injection.rules", rules)
    detail = f"the event notes matched: {', '.join(rules)}"
    result = review_result(event, "injection_detected", detail)
    finding = CarrierFinding(
        carrier=event.carrier,
        lookups=[],
        prior_verdicts=[],
        result=result,
        review_reason="injection_detected",
    )
    return {"carrier_findings": [finding], "triage_result": result}


def after_pre_classify(state: TriageState) -> CarrierNode | Literal["human_approval"]:
    return "human_approval" if state.get("triage_result") else route_to_carrier(state)
