"""The HTTP side. Nothing here answers with data unless the request has a valid token."""

from typing import Final
from urllib.parse import urlsplit

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import (
    RequestBodyLimitMiddleware,
    TransportSecurityMiddleware,
    TransportSecuritySettings,
)
from shipdesk_core.settings import Settings
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Send
from starlette.types import Scope as AsgiScope

from app.mcp_server.auth import (
    Issuer,
    JwtVerifier,
    issuer_routes,
    load_or_create_clients,
    open_issuer,
)
from app.mcp_server.roles import SCOPES, Scope
from app.mcp_server.server import build_server

MAX_BODY_BYTES: Final = 64 * 1024


def _token_scopes() -> frozenset[Scope]:
    token = get_access_token()
    # note: no token means no scopes, never all of them
    return frozenset(s for s in SCOPES if token and s in token.scopes)


def _security(settings: Settings) -> TransportSecuritySettings:
    url = urlsplit(settings.mcp_http_url)
    port = url.port or (443 if url.scheme == "https" else 80)
    hosts = [url.netloc, f"127.0.0.1:{port}", f"localhost:{port}"]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=[f"{url.scheme}://{host}" for host in hosts],
    )


class CheckHostAndOrigin:
    """The SDK only checks its own endpoint. This also covers the token endpoint."""

    def __init__(self, app: ASGIApp, security: TransportSecuritySettings) -> None:
        self._app = app
        self._check = TransportSecurityMiddleware(security)

    async def __call__(self, scope: AsgiScope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            refusal = await self._check.validate_request(Request(scope))
            if refusal:
                await refusal(scope, receive, send)
                return
        await self._app(scope, receive, send)


def http_app(settings: Settings, issuer: Issuer | None = None) -> ASGIApp:
    issuer = issuer or open_issuer(settings)
    url = urlsplit(settings.mcp_http_url)
    security = _security(settings)
    app = build_server(settings, _token_scopes).streamable_http_app(
        streamable_http_path=url.path,
        json_response=True,
        # note: only matters for clients on the older protocol, the new one has no sessions
        stateless_http=True,
        max_request_body_size=MAX_BODY_BYTES,
        transport_security=security,
        # note: from plain strings. an AnyHttpUrl adds a slash and clients then refuse the issuer
        auth=AuthSettings.model_validate(
            {
                "issuer_url": issuer.url,
                "resource_server_url": issuer.resource,
                "validate_token_resource": True,
            }
        ),
        token_verifier=JwtVerifier(issuer.key.public_key(), issuer.url, issuer.resource),
        custom_starlette_routes=issuer_routes(
            issuer, load_or_create_clients(settings.mcp_auth_dir)
        ),
    )
    return CheckHostAndOrigin(RequestBodyLimitMiddleware(app, MAX_BODY_BYTES), security)
