"""Routing is a lookup, so it costs no model call and gives the same answer every time."""

from typing import Final, Literal

from shipdesk_core.schemas import CarrierId

from app.graph.state import TriageState

CarrierNode = Literal["dhl_agent", "maersk_agent", "regional_agent"]

ROUTES: Final[dict[CarrierId, CarrierNode]] = {
    "dhl": "dhl_agent",
    "maersk": "maersk_agent",
    "regional_ground": "regional_agent",
}


def route_to_carrier(state: TriageState) -> CarrierNode:
    return ROUTES[state["event"].carrier]
