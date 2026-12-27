"""Who may do what. The same table for a stdio process and for an OAuth client."""

from typing import Final, Literal, get_args

Scope = Literal["shipments:read", "notify:write", "events:ingest"]
Role = Literal["client", "specialist", "executor"]

ROLE_SCOPES: Final[dict[Role, frozenset[Scope]]] = {
    # note: outside clients. notify:write would let them skip the approval
    "client": frozenset({"shipments:read", "events:ingest"}),
    "specialist": frozenset({"shipments:read"}),
    "executor": frozenset({"notify:write"}),
}
SCOPES: Final[tuple[Scope, ...]] = get_args(Scope)
