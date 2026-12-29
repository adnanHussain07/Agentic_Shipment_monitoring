"""Who may do what. The same table for a stdio process and for an OAuth client."""

from dataclasses import dataclass
from typing import Final, Literal, get_args

from pydantic import Field
from shipdesk_core.schemas import Contract, ShipmentId

Scope = Literal["shipments:read", "notify:write", "events:ingest"]
Role = Literal["client", "specialist", "executor"]

ROLE_SCOPES: Final[dict[Role, frozenset[Scope]]] = {
    # note: outside clients. notify:write would let them skip the approval
    "client": frozenset({"shipments:read", "events:ingest"}),
    "specialist": frozenset({"shipments:read"}),
    # note: nothing by itself. it can only ask for a token for one message
    "executor": frozenset(),
}
SCOPES: Final[tuple[Scope, ...]] = get_args(Scope)


class ActionGrant(Contract):
    """The one thing an action token is good for."""

    run_id: str = Field(min_length=1, max_length=200)
    shipment_id: ShipmentId
    action: Literal["notify_customer"] = "notify_customer"


@dataclass(frozen=True)
class Caller:
    """Who is asking, worked out from the token or from how the process was started."""

    scopes: frozenset[Scope]
    grant: ActionGrant | None = None
    token_id: str = ""
    expires_at: int = 0
