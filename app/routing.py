"""Which model answers. Plain code decides, so routing costs no model call."""

from typing import Final, Literal

from shipdesk_core.schemas import Contract, EdiCode, ExceptionEvent

Tier = Literal["fast", "strong"]
RouteReason = Literal[
    "clear_event",
    "carrier_notes",
    "unclear_code",
    "earlier_review",
    "draft_reroute",
    "fast_unavailable",
]
# note: lateness without a cause, a possible reroute, and the aftermath of one
UNCLEAR_CODES: Final[frozenset[EdiCode]] = frozenset({"XL", "CC", "RT"})


class Route(Contract):
    tier: Tier
    reasons: list[RouteReason]


def first_route(event: ExceptionEvent, *, reviewed_before: bool) -> Route:
    reasons: list[RouteReason] = []
    if (event.raw_payload.notes or "").strip():
        reasons.append("carrier_notes")
    if event.event_code in UNCLEAR_CODES:
        reasons.append("unclear_code")
    if reviewed_before:
        reasons.append("earlier_review")
    if reasons:
        return Route(tier="strong", reasons=reasons)
    return Route(tier="fast", reasons=["clear_event"])


def escalated(route: Route, reason: RouteReason) -> Route:
    return Route(tier="strong", reasons=[*route.reasons, reason])


def is_outage(error: Exception) -> bool:
    """The model can't be reached. A request that is wrong itself is wrong on every model."""
    # note: imported here, the MCP server reads the route types and must start without this library
    from anthropic import APIConnectionError, APIStatusError

    if isinstance(error, APIStatusError):
        return error.status_code >= 500 or error.status_code in (408, 429)
    return isinstance(error, APIConnectionError)
