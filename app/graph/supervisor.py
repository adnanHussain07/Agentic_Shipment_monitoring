"""Routing is a lookup, so it costs no model call and gives the same answer every time."""

from typing import Final, Literal

from shipdesk_core.schemas import CarrierId

from app.graph.state import TriageState
from observability.instrumentation import agent_span

CarrierNode = Literal["dhl_agent", "maersk_agent", "regional_agent"]

ROUTING_VERSION: Final = "1"

ROUTES: Final[dict[CarrierId, CarrierNode]] = {
    "dhl": "dhl_agent",
    "maersk": "maersk_agent",
    "regional_ground": "regional_agent",
}


def route_to_carrier(state: TriageState) -> CarrierNode:
    # note: plain code, but it is the hop every trace starts with
    with agent_span("supervisor", "shipdesk.supervisor", ROUTING_VERSION) as span:
        node = ROUTES[state["event"].carrier]
        span.set_attributes(
            {"shipdesk.carrier": state["event"].carrier, "shipdesk.route.node": node}
        )
        return node
