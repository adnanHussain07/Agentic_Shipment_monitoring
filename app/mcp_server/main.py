"""Start the MCP server, or print a token for a client that can't log in itself."""

import argparse
import logging
import sys
from collections.abc import Sequence
from typing import get_args
from urllib.parse import urlsplit

import anyio
import uvicorn
from mcp.server.stdio import stdio_server
from shipdesk_core.settings import Settings

from app.mcp_server.auth import AuthNotSetUp, JwtVerifier, caller_of, open_issuer
from app.mcp_server.http import http_app
from app.mcp_server.roles import ROLE_SCOPES, Caller, Role
from app.mcp_server.server import GetCaller, build_server
from observability.otel_config import tracing

SERVICE = "shipdesk-mcp"


def _stdio_caller(settings: Settings, role: Role) -> GetCaller:
    """Reading only needs the role. To send a message the process needs a token, like over HTTP."""
    if settings.mcp_action_token is None:
        return lambda: Caller(ROLE_SCOPES[role])
    token = settings.mcp_action_token.get_secret_value()
    issuer = open_issuer(settings)
    verifier = JwtVerifier(issuer.key.public_key(), issuer.url, issuer.resource)
    # note: checked at every call, it can expire while the process runs
    return lambda: caller_of(verifier.claims(token))


async def _stdio(settings: Settings, caller: GetCaller) -> None:
    server = build_server(settings, caller)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def main(argv: Sequence[str] | None = None) -> int:
    settings = Settings()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transport", choices=("stdio", "http"), default=settings.mcp_transport)
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on (http)")
    parser.add_argument(
        "--role",
        choices=[role for role in get_args(Role) if ROLE_SCOPES[role]],
        help="what this stdio process may do, client by default. sending needs a token",
    )
    parser.add_argument(
        "--print-token", action="store_true", help="print a short-lived client token and exit"
    )
    args = parser.parse_args(argv)
    if args.print_token:
        # note: always the plain client, it can only read and hand in events
        try:
            print(open_issuer(settings).token("client"))
        except AuthNotSetUp as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    if args.transport == "http":
        if args.role:
            parser.error("--role is for stdio only")
        port = urlsplit(settings.mcp_http_url).port
        if port is None:
            parser.error("MCP_HTTP_URL needs a port")
        from app.graph.checkpointer import DatabaseUnavailable, database_url

        try:
            if settings.checkpointer_backend == "postgres":
                database_url(settings)
            app = http_app(settings)
        except (AuthNotSetUp, DatabaseUnavailable) as exc:
            print(exc, file=sys.stderr)
            return 1
        with tracing(settings, service=SERVICE):
            uvicorn.run(app, host=args.host, port=port, log_level="info")
        return 0
    try:
        caller = _stdio_caller(settings, args.role or "client")
    except AuthNotSetUp as exc:
        print(exc, file=sys.stderr)
        return 1
    # note: stdout belongs to the protocol, one stray line there breaks the client
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    # note: a client kills this process 2 seconds after closing it, so sending has to be quick.
    # quiet, because a client that sends traces warns about it already
    with tracing(settings, service=SERVICE, quiet=True, send_seconds=1.0):
        anyio.run(_stdio, settings, caller)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
