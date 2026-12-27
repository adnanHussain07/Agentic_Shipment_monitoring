"""Scorecards are data to read, not an action, so they are a resource."""

from typing import Final, get_args

from mcp import MCPError
from mcp.types import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    ReadResourceResult,
    Resource,
    ResourceTemplate,
    TextResourceContents,
)
from shipdesk_core.schemas import CarrierId, ToolError
from shipdesk_core.tools import get_carrier_scorecard, invalid_argument

from app.mcp_server.errors import missing_scope
from app.mcp_server.roles import Scope

SCOPE: Final[Scope] = "shipments:read"
_PREFIX: Final = "scorecard://"
_JSON: Final = "application/json"
_ABOUT: Final = "On-time rate, false-positive rate and notes for one carrier."


def _refused(code: int, error: ToolError) -> MCPError:
    # note: resources have no error result like tools do, so our error goes into data
    return MCPError(code, error.message, error.model_dump())


def visible_resources(scopes: frozenset[Scope]) -> list[Resource]:
    if SCOPE not in scopes:
        return []
    return [
        Resource(
            name=f"{carrier} scorecard",
            uri=f"{_PREFIX}{carrier}",
            description=_ABOUT,
            mime_type=_JSON,
        )
        for carrier in get_args(CarrierId)
    ]


def visible_templates(scopes: frozenset[Scope]) -> list[ResourceTemplate]:
    if SCOPE not in scopes:
        return []
    return [
        ResourceTemplate(
            name="carrier scorecard",
            uri_template=f"{_PREFIX}{{carrier}}",
            description=_ABOUT,
            mime_type=_JSON,
        )
    ]


def read_resource(uri: str, scopes: frozenset[Scope]) -> ReadResourceResult:
    if SCOPE not in scopes:
        raise _refused(INVALID_REQUEST, missing_scope(SCOPE))
    if not uri.startswith(_PREFIX):
        raise _refused(INVALID_PARAMS, invalid_argument("Unknown resource."))
    card = get_carrier_scorecard(uri.removeprefix(_PREFIX))
    if isinstance(card, ToolError):
        raise _refused(INVALID_PARAMS, card)
    text = TextResourceContents(uri=uri, mime_type=_JSON, text=card.model_dump_json())
    return ReadResourceResult(contents=[text])
