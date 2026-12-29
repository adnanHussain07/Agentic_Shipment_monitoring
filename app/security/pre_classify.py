"""The first node. A run that may not go to a model goes to a person instead."""

from typing import Literal

from shipdesk_core.answers import ReviewReason, review_result
from shipdesk_core.untrusted import check_event

from app.graph.state import CarrierFinding, TriageState
from app.graph.supervisor import CarrierNode, route_to_carrier
from observability.instrumentation import step_span


def _stop(state: TriageState) -> tuple[ReviewReason, str] | None:
    with step_span("pre_classify") as span:
        rules = check_event(state["event"])
        span.set_attribute("shipdesk.injection.found", bool(rules))
        # note: first, so a flood of injected events still shows as an injection
        if rules:
            span.set_attribute("shipdesk.injection.rules", rules)
            return "injection_detected", f"the event notes matched: {', '.join(rules)}"
        over_limit = state.get("over_run_limit", False)
        span.set_attribute("shipdesk.run.over_limit", over_limit)
        if over_limit:
            return "run_limit", "too many runs for this shipment within an hour"
    return None


def pre_classify(state: TriageState) -> TriageState:
    event = state["event"]
    stopped = _stop(state)
    if stopped is None:
        return {}
    reason, detail = stopped
    result = review_result(event, reason, detail)
    finding = CarrierFinding(
        carrier=event.carrier, lookups=[], prior_verdicts=[], result=result, review_reason=reason
    )
    return {"carrier_findings": [finding], "triage_result": result}


def after_pre_classify(state: TriageState) -> CarrierNode | Literal["human_approval"]:
    return "human_approval" if state.get("triage_result") else route_to_carrier(state)
