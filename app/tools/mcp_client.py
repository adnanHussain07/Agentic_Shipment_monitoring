"""The graph's tools over MCP. The graph is synchronous, the SDK is not, so this sits between."""

import logging
import sys
import threading
from collections.abc import Iterator, Mapping
from contextlib import AbstractAsyncContextManager, AbstractContextManager, contextmanager
from typing import Any, Final

import httpx2
from anyio.from_thread import BlockingPortal, start_blocking_portal
from mcp import Client, StdioServerParameters, stdio_client
from mcp.client.auth.extensions.client_credentials import ClientCredentialsOAuthProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, ValidationError
from shipdesk_core.schemas import (
    CustomsCheck,
    NotificationReceipt,
    NotifyCustomerInput,
    ShipmentHistory,
    ToolError,
)
from shipdesk_core.settings import Settings
from shipdesk_core.tools import ToolOutcome, invalid_argument

from app.mcp_server.auth import client_secret
from app.mcp_server.errors import unavailable
from app.mcp_server.roles import ROLE_SCOPES, Role
from app.storage import CaseStore
from app.tools.gateway import InProcessTools, ToolGateway
from observability.instrumentation import sending
from observability.otel_config import tracing_is_on

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS: Final = 30.0
_RETURNS: Final[Mapping[str, type[ShipmentHistory] | type[CustomsCheck]]] = {
    "get_shipment_history": ShipmentHistory,
    "check_customs_calendar": CustomsCheck,
}


class _TokenMemory:
    """Tokens are kept in memory only, never on disk."""

    def __init__(self) -> None:
        self._tokens: OAuthToken | None = None
        self._client: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self._tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self._client

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._client = client_info


def _tracing_env(settings: Settings) -> dict[str, str]:
    """The server follows this process, or its own .env could make it send when we don't."""
    env = {
        "TRACE_EXPORT": settings.trace_export if tracing_is_on() else "none",
        "TRACE_JSONL_PATH": str(settings.trace_jsonl_path),
        "CAPTURE_TOOL_IO": settings.capture_tool_io,
    }
    if env["TRACE_EXPORT"] == "langfuse" and settings.langfuse_secret_key:
        env["LANGFUSE_HOST"] = settings.langfuse_host
        env["LANGFUSE_PROJECT_ID"] = settings.langfuse_project_id or ""
        env["LANGFUSE_SECRET_KEY"] = settings.langfuse_secret_key.get_secret_value()
    if env["TRACE_EXPORT"] == "otlp":
        env["OTEL_EXPORTER_OTLP_ENDPOINT"] = settings.otel_exporter_otlp_endpoint or ""
    return env


def _stdio(settings: Settings, role: Role) -> AbstractAsyncContextManager[Any]:
    # note: the SDK passes on only a few safe variables, so say what the server needs
    env: dict[str, str] = {"CHECKPOINTER_BACKEND": settings.checkpointer_backend}
    env |= _tracing_env(settings)
    if role == "executor":
        env["DATABASE_URL"] = settings.database_url.get_secret_value()
        env["SQLITE_PATH"] = str(settings.sqlite_path)
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp_server.main", "--transport", "stdio", "--role", role],
        env=env,
    )
    return stdio_client(server, errlog=sys.__stderr__ or sys.stderr)


@contextmanager
def _http(settings: Settings, role: Role, portal: BlockingPortal) -> Iterator[Any]:
    login = ClientCredentialsOAuthProvider(
        server_url=settings.mcp_http_url,
        storage=_TokenMemory(),
        client_id=role,
        client_secret=client_secret(settings, role).get_secret_value(),
        scope=" ".join(sorted(ROLE_SCOPES[role])),
        issuer=settings.mcp_auth_issuer,
    )
    http = httpx2.AsyncClient(auth=login, timeout=TIMEOUT_SECONDS)
    with portal.wrap_async_context_manager(http):
        yield streamable_http_client(settings.mcp_http_url, http_client=http)


class _Connection:
    """One MCP session for one role, with its own event loop thread."""

    def __init__(self, settings: Settings, role: Role) -> None:
        self._opened = self._open(settings, role)
        self._portal, self._client = self._opened.__enter__()

    @staticmethod
    @contextmanager
    def _open(settings: Settings, role: Role) -> Iterator[tuple[BlockingPortal, Client]]:
        with start_blocking_portal() as portal:
            if settings.mcp_transport == "http":
                with (
                    _http(settings, role, portal) as transport,
                    portal.wrap_async_context_manager(
                        Client(transport, read_timeout_seconds=TIMEOUT_SECONDS)
                    ) as client,
                ):
                    yield portal, client
            else:
                client = Client(_stdio(settings, role), read_timeout_seconds=TIMEOUT_SECONDS)
                with portal.wrap_async_context_manager(client) as opened:
                    yield portal, opened

    def call(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        answer: CallToolResult = self._portal.call(self._client.call_tool, name, arguments)
        return answer

    def close(self) -> None:
        try:
            self._opened.__exit__(None, None, None)
        except Exception as exc:
            logger.warning("closing the MCP connection failed: %s", type(exc).__name__)


class _Session:
    """Connects on first use and reconnects once, because every tool is safe to repeat."""

    def __init__(self, settings: Settings, role: Role) -> None:
        self._settings = settings
        self._role = role
        self._lock = threading.Lock()
        self._current: _Connection | None = None

    def _connection(self) -> _Connection:
        with self._lock:
            if self._current is None:
                self._current = _Connection(self._settings, self._role)
            return self._current

    def _drop(self, broken: _Connection) -> None:
        with self._lock:
            # note: another thread may have reconnected already
            if self._current is not broken:
                return
            self._current = None
        broken.close()

    def call(self, name: str, arguments: dict[str, Any]) -> CallToolResult | ToolError:
        for _ in range(2):
            connection: _Connection | None = None
            try:
                connection = self._connection()
                with sending(arguments, self._settings.capture_tool_io):
                    return connection.call(name, arguments)
            except Exception as exc:
                # note: type only, the text could hold a url, a path or a token
                logger.warning("MCP call %s failed: %s", name, type(exc).__name__)
                if connection:
                    self._drop(connection)
        return unavailable(name)

    def close(self) -> None:
        with self._lock:
            current, self._current = self._current, None
        if current:
            current.close()


def _parse[T: BaseModel](
    name: str, answer: CallToolResult | ToolError, returns: type[T]
) -> T | ToolError:
    """Back into our own types, or scan notes would get past the taint check."""
    if isinstance(answer, ToolError):
        return answer
    try:
        if answer.is_error:
            [block] = answer.content
            if not isinstance(block, TextContent):
                raise ValueError("an error without text")
            return ToolError.model_validate_json(block.text)
        content = dict(answer.structured_content)
        fields = {k: v for k, v in content.items() if k not in returns.model_computed_fields}
        parsed = returns.model_validate(fields)
        # note: calculated fields are calculated again here, a different value means a bad server
        if parsed.model_dump(mode="json") != content:
            raise ValueError("the result changed on the way")
    except (ValidationError, ValueError, TypeError):
        logger.warning("MCP result of %s could not be read", name)
        return unavailable(name)
    return parsed


class McpTools:
    """Two logins: the one that reads can't notify, and the one that notifies can't read."""

    def __init__(self, settings: Settings) -> None:
        self._reader = _Session(settings, "specialist")
        self._executor = _Session(settings, "executor")

    def lookup(self, name: str, tool_input: object) -> ToolOutcome:
        if name not in _RETURNS or not isinstance(tool_input, dict):
            return invalid_argument(f"Unknown tool or input for {name!r}.")
        return _parse(name, self._reader.call(name, tool_input), _RETURNS[name])

    def notify(self, request: NotifyCustomerInput) -> NotificationReceipt | ToolError:
        answer = self._executor.call("notify_customer", request.model_dump(mode="json"))
        return _parse("notify_customer", answer, NotificationReceipt)

    def close(self) -> None:
        self._reader.close()
        self._executor.close()


@contextmanager
def _over_mcp(settings: Settings) -> Iterator[ToolGateway]:
    tools = McpTools(settings)
    try:
        yield tools
    finally:
        tools.close()


@contextmanager
def _in_process(store: CaseStore) -> Iterator[ToolGateway]:
    yield InProcessTools(store)


def open_tools(settings: Settings, store: CaseStore) -> AbstractContextManager[ToolGateway]:
    # note: a memory store lives in this process, a server would write to an empty one of its own
    if settings.checkpointer_backend == "memory":
        return _in_process(store)
    return _over_mcp(settings)
