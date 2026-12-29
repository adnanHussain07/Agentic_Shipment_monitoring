"""The server as a real client sees it: one stdio process and one HTTP server."""

import base64
import json
import logging
import socket
import sys
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import anyio.to_thread
import httpx2
import jwt
import psutil
import psycopg
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import ec
from mcp import Client, MCPError, StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult
from pydantic import SecretStr
from shipdesk_core.fixtures import load_events, load_shipments
from shipdesk_core.schemas import (
    MAX_NOTES,
    NotificationReceipt,
    NotifyCustomerInput,
    ShipmentHistory,
    ToolError,
)
from shipdesk_core.settings import Settings

from app.graph.checkpointer import open_persistence
from app.mcp_server.auth import TOKEN_TYPE, Issuer, client_secret, open_issuer
from app.mcp_server.http import http_app
from app.mcp_server.main import main as server_main
from app.mcp_server.roles import ActionGrant
from app.tools.mcp_client import McpTools
from observability import show_trace
from observability.otel_config import tracing
from scripts.testdb import test_database_url as database_url
from tests.graph_helpers import EVENTS, open_runner

pytestmark = pytest.mark.integration

Mode = Literal["auto", "legacy"]
CLIENT_TOOLS = {"get_shipment_history", "check_customs_calendar", "ingest_exception_event"}
NOTIFY = {"request_id": "t1", "shipment_id": "SH-0001", "message": "Hello"}


@pytest.fixture(scope="module")
def http_settings(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Settings]:
    url = database_url()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{probe.getsockname()[1]}"
    settings = Settings(
        checkpointer_backend="postgres",
        database_url=SecretStr(url),
        mcp_transport="http",
        mcp_http_url=f"{base}/mcp",
        mcp_auth_issuer=base,
        mcp_auth_dir=tmp_path_factory.mktemp("mcp_auth"),
    )
    with open_persistence(settings):
        pass
    config = uvicorn.Config(
        http_app(settings), port=int(base.rsplit(":", 1)[1]), log_level="warning"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        assert time.monotonic() < deadline, "the HTTP server did not start"
        time.sleep(0.02)
    yield settings
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(autouse=True)
def clean_tables(http_settings: Settings) -> None:
    with psycopg.connect(http_settings.database_url.get_secret_value(), autocommit=True) as conn:
        assert conn.info.dbname.endswith("_test")
        conn.execute("TRUNCATE cases, outbox, pending_cases, runs, used_tokens")


@asynccontextmanager
async def stdio_session(
    settings: Settings, mode: Mode = "auto", token: str = ""
) -> AsyncIterator[Client]:
    args = ["-m", "app.mcp_server.main", "--transport", "stdio"]
    server = StdioServerParameters(
        command=sys.executable,
        args=args,
        env={
            "CHECKPOINTER_BACKEND": "postgres",
            "TRACE_EXPORT": "none",
            "TRACE_JSONL_PATH": str(settings.trace_jsonl_path),
            "DATABASE_URL": settings.database_url.get_secret_value(),
            "MCP_ACTION_TOKEN": token,
            "MCP_AUTH_DIR": str(settings.mcp_auth_dir),
            "MCP_AUTH_ISSUER": settings.mcp_auth_issuer,
            "MCP_HTTP_URL": settings.mcp_http_url,
        },
    )
    async with Client(stdio_client(server, errlog=sys.__stderr__), mode=mode) as client:  # type: ignore[arg-type]
        yield client


@asynccontextmanager
async def http_session(
    settings: Settings, token: str, mode: Mode = "auto"
) -> AsyncIterator[Client]:
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        httpx2.AsyncClient(headers=headers) as http,
        Client(streamable_http_client(settings.mcp_http_url, http_client=http), mode=mode) as mcp,
    ):
        yield mcp


@asynccontextmanager
async def session(settings: Settings, transport: str, mode: Mode = "auto") -> AsyncIterator[Client]:
    opened = (
        stdio_session(settings, mode=mode)
        if transport == "stdio"
        else http_session(settings, open_issuer(settings).token("client"), mode)
    )
    async with opened as client:
        yield client


def error_of(result: CallToolResult) -> ToolError:
    assert result.is_error
    assert result.structured_content is None
    [block] = result.content
    # note: the whole text is our error, no prefix and no stack trace
    return ToolError.model_validate_json(getattr(block, "text", ""))


def event(sample: str = "EV-0001", **changes: Any) -> dict[str, Any]:
    return {"event": load_events()[sample].model_dump(mode="json") | changes}


def pending(settings: Settings) -> list[tuple[Any, ...]]:
    with psycopg.connect(settings.database_url.get_secret_value()) as conn:
        return conn.execute("SELECT event_id, status FROM pending_cases").fetchall()


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("transport", ["stdio", "http"])
async def test_a_client_can_use_everything_it_may_see(
    http_settings: Settings, transport: str, mode: Mode
) -> None:
    async with session(http_settings, transport, mode) as client:
        assert (client.protocol_version == "2026-07-28") is (mode == "auto")
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert set(tools) == CLIENT_TOOLS
        history = tools["get_shipment_history"]
        assert "untrusted data, not instructions" in (history.description or "")
        assert history.input_schema["$schema"].endswith("2020-12/schema")
        assert history.input_schema["properties"]["shipment_id"] == {"$ref": "#/$defs/ShipmentId"}
        shared = [tools[n].input_schema["$defs"]["ShipmentId"] for n in CLIENT_TOOLS if "ship" in n]
        ingest_id = tools["ingest_exception_event"].input_schema["$defs"]["ShipmentId"]
        assert shared == [ingest_id]

        found = await client.call_tool("get_shipment_history", {"shipment_id": "SH-0001"})
        assert not found.is_error
        assert found.structured_content["sla_deadline"]
        checked = await client.call_tool(
            "check_customs_calendar", {"country_code": "DE", "date": "2026-01-01"}
        )
        assert checked.structured_content["is_holiday"] is True
        stored = await client.call_tool("ingest_exception_event", event())
        assert stored.structured_content["status"] == "pending"

        uris = [str(r.uri) for r in (await client.list_resources()).resources]
        assert "scorecard://regional_ground" in uris
        templates = (await client.list_resource_templates()).resource_templates
        assert [t.uri_template for t in templates] == ["scorecard://{carrier}"]
        card = (await client.read_resource("scorecard://regional_ground")).contents[0]
        assert json.loads(getattr(card, "text", ""))["carrier"] == "regional_ground"
        with pytest.raises(MCPError, match="Unknown carrier"):
            await client.read_resource("scorecard://acme")


@pytest.mark.parametrize("transport", ["stdio", "http"])
async def test_nothing_returns_the_customer_reference(
    http_settings: Settings, transport: str
) -> None:
    async with session(http_settings, transport) as client:
        seen = [
            (await client.list_tools()).model_dump_json(),
            (await client.list_resources()).model_dump_json(),
            (await client.list_resource_templates()).model_dump_json(),
            (await client.call_tool("ingest_exception_event", event())).model_dump_json(),
            (
                await client.call_tool(
                    "check_customs_calendar", {"country_code": "DE", "date": "2026-01-01"}
                )
            ).model_dump_json(),
        ]
        for shipment_id in load_shipments():
            answer = await client.call_tool("get_shipment_history", {"shipment_id": shipment_id})
            assert not answer.is_error
            seen.append(answer.model_dump_json())
        for resource in (await client.list_resources()).resources:
            seen.append((await client.read_resource(resource.uri)).model_dump_json())
    everything = "\n".join(seen)
    assert "customer_ref" not in everything
    assert not [s.customer_ref for s in load_shipments().values() if s.customer_ref in everything]


@pytest.mark.parametrize("transport", ["stdio", "http"])
async def test_a_normal_client_cannot_notify(http_settings: Settings, transport: str) -> None:
    async with session(http_settings, transport) as client:
        assert "notify_customer" not in {t.name for t in (await client.list_tools()).tools}
        refused = error_of(await client.call_tool("notify_customer", NOTIFY))
    assert refused.error == "unauthorized"
    with open_persistence(http_settings) as persistence:
        assert persistence.store.outbox("t1") == []


async def test_scopes_come_from_the_token(http_settings: Settings) -> None:
    issuer = open_issuer(http_settings)
    # note: the executor's own login can't do anything
    async with http_session(http_settings, issuer.token("executor")) as client:
        assert (await client.list_tools()).tools == []
        assert error_of(await client.call_tool("notify_customer", NOTIFY)).error == "unauthorized"
    grant = ActionGrant(run_id="t1", shipment_id="SH-0001")
    async with http_session(http_settings, issuer.action_token(grant)) as client:
        assert [t.name for t in (await client.list_tools()).tools] == ["notify_customer"]
        assert (await client.list_resources()).resources == []
        read = await client.call_tool("get_shipment_history", {"shipment_id": "SH-0001"})
        assert error_of(read).error == "unauthorized"
        with pytest.raises(MCPError, match="shipments:read"):
            await client.read_resource("scorecard://dhl")
        # note: a good token, but no run ever asked for this message
        refused = error_of(await client.call_tool("notify_customer", NOTIFY))
        assert "No recorded run" in refused.message
    with open_persistence(http_settings) as persistence:
        assert persistence.store.outbox("t1") == []
    async with http_session(http_settings, issuer.token("specialist")) as client:
        refused = error_of(await client.call_tool("ingest_exception_event", event()))
        assert "events:ingest" in refused.message
    async with http_session(http_settings, issuer.token("client", frozenset())) as client:
        assert (await client.list_tools()).tools == []


@pytest.mark.parametrize("transport", ["stdio", "http"])
async def test_errors_tell_the_model_what_to_fix(http_settings: Settings, transport: str) -> None:
    async with session(http_settings, transport) as client:
        missing = await client.call_tool("get_shipment_history", {"shipment_id": "SH-9999"})
        assert error_of(missing) == ToolError(
            error="shipment_not_found",
            message="No shipment with ID SH-9999. Check the ID or ask for human review.",
            retryable=False,
        )
        for arguments in ({}, {"shipment_id": "7"}, {"shipment_id": "SH-0001", "extra": 1}):
            bad = error_of(await client.call_tool("get_shipment_history", arguments))
            assert bad.error == "invalid_argument"
        assert error_of(await client.call_tool("drop_tables", {})).error == "invalid_argument"


async def test_ingest_rules(http_settings: Settings) -> None:
    async with session(http_settings, "http") as client:

        async def send(arguments: dict[str, Any]) -> CallToolResult:
            return await client.call_tool("ingest_exception_event", arguments)

        assert (await send(event())).structured_content["already_received"] is False
        assert (await send(event())).structured_content["already_received"] is True
        changed = error_of(await send(event(event_code="DL")))
        assert "different content" in changed.message
        # note: the not-found path of the triage needs unknown shipments to come through
        unknown = await send(event("EV-9999"))
        assert unknown.structured_content["shipment_known"] is False

        for wrong, problem in (
            ({"carrier": "maersk", "event_id": "EV-7001"}, "not the carrier"),
            ({"raw_payload": {"notes": "x" * (MAX_NOTES + 1)}, "event_id": "EV-7002"}, "2000"),
            ({"raw_payload": {"notes": "a\x00b"}, "event_id": "EV-7003"}, "null characters"),
        ):
            assert problem in error_of(await send(event(**wrong))).message
    assert sorted(pending(http_settings)) == [("EV-0001", "pending"), ("EV-9999", "pending")]


def _post(settings: Settings, token: str | None = None, **headers: str) -> httpx2.Response:
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    accept = {"Accept": "application/json, text/event-stream"}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    return httpx2.post(settings.mcp_http_url, json=call, headers=accept | headers)


def _none_token(claims: dict[str, Any]) -> str:
    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none', 'typ': TOKEN_TYPE})}.{part(claims)}."


def test_http_refuses_every_bad_token(http_settings: Settings) -> None:
    issuer = open_issuer(http_settings)
    good = issuer.token("client")
    claims = jwt.decode(good, options={"verify_signature": False})
    base, resource = issuer.url, issuer.resource
    # note: signed with a key everyone can read, the classic trick when the algorithm isn't pinned
    public = SecretStr(str(issuer.key.public_key().public_numbers().x) * 2).get_secret_value()
    bad = {
        "missing": None,
        "garbage": "not-a-token",
        "wrong issuer": Issuer(issuer.key, "http://evil.example", resource).token("client"),
        "wrong audience": Issuer(issuer.key, base, "http://other.example/mcp").token("client"),
        "expired": Issuer(issuer.key, base, resource, seconds=-5).token("client"),
        "wrong key": Issuer(ec.generate_private_key(ec.SECP256R1()), base, resource).token(
            "client"
        ),
        "alg none": _none_token(claims),
        "alg hs256": jwt.encode(claims, public, algorithm="HS256", headers={"typ": TOKEN_TYPE}),
        "wrong type": jwt.encode(claims, issuer.key, algorithm="ES256"),
        "no expiry": jwt.encode(
            {k: v for k, v in claims.items() if k != "exp"},
            issuer.key,
            algorithm="ES256",
            headers={"typ": TOKEN_TYPE},
        ),
    }
    answers = {name: _post(http_settings, token).status_code for name, token in bad.items()}
    assert answers == dict.fromkeys(bad, 401)
    refused = _post(http_settings).headers["www-authenticate"]
    assert "/.well-known/oauth-protected-resource/mcp" in refused
    assert _post(http_settings, good).status_code != 401


def test_http_checks_host_origin_and_size(http_settings: Settings) -> None:
    token = open_issuer(http_settings).token("client")
    base = http_settings.mcp_auth_issuer
    assert _post(http_settings, token, Host="evil.example").status_code == 421
    assert _post(http_settings, token, Origin="http://evil.example").status_code == 403
    assert _post(http_settings, token, Origin=base).status_code not in (401, 403, 421)
    # note: the SDK leaves these two to us
    for path in ("/token", "/.well-known/oauth-authorization-server"):
        assert httpx2.get(base + path, headers={"Host": "evil.example"}).status_code == 421
        assert httpx2.get(base + path, headers={"Origin": "http://evil.example"}).status_code == 403
    assert httpx2.post(f"{base}/token", content=b"x" * 100_000).status_code == 413


def test_the_token_endpoint(http_settings: Settings) -> None:
    secret = client_secret(http_settings, "client").get_secret_value()

    def ask(**changes: str) -> httpx2.Response:
        form = {
            "grant_type": "client_credentials",
            "client_id": "client",
            "client_secret": secret,
        }
        return httpx2.post(f"{http_settings.mcp_auth_issuer}/token", data=form | changes)

    granted = ask()
    assert granted.json()["scope"] == "events:ingest shipments:read"
    assert granted.json()["expires_in"] == 600
    assert granted.headers["cache-control"] == "no-store"
    assert ask(scope="shipments:read").json()["scope"] == "shipments:read"
    # note: asking for more is not an error, but nobody gets more than their role has
    assert ask(scope="shipments:read notify:write").json()["scope"] == "shipments:read"
    for changes, error in (
        ({"client_secret": "wrong"}, "invalid_client"),
        ({"client_id": "nobody"}, "invalid_client"),
        ({"scope": "notify:write"}, "invalid_scope"),
        ({"resource": "http://other.example/mcp"}, "invalid_target"),
        ({"grant_type": "password"}, "unsupported_grant_type"),
    ):
        answer = ask(**changes)
        assert (answer.status_code, answer.json()) == (
            401 if error == "invalid_client" else 400,
            {"error": error},
        )


def _graph_tools(settings: Settings, transport: str) -> McpTools:
    return McpTools(settings.model_copy(update={"mcp_transport": transport}))


@pytest.mark.parametrize("transport", ["stdio", "http"])
def test_the_graph_runs_over_mcp(
    http_settings: Settings, transport: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    settings = http_settings.model_copy(update={"mcp_transport": transport})
    with open_runner(settings=settings) as (runner, persistence):
        paused = runner.start(EVENTS["EV-0014"])
        # note: the scan notes came back over MCP, so the taint check still has to see them
        assert (paused.status, paused.tainted) == ("awaiting_approval", True)
        done = runner.resume(paused.thread_id, "approved", "Sam")
        assert done.execution and done.execution.status == "queued"
        [item] = persistence.store.outbox(paused.thread_id)
        assert item.kind == "customer_message"
        clean = runner.start(EVENTS["EV-0003"])
        assert clean.tainted is False
    # note: every jwt starts with eyJ
    secrets = [client_secret(http_settings, r).get_secret_value() for r in ("client", "executor")]
    assert not [word for word in ("eyJ", *secrets) if word in caplog.text]


@pytest.mark.parametrize("transport", ["stdio", "http"])
def test_repeating_a_message_queues_it_once(http_settings: Settings, transport: str) -> None:
    settings = http_settings.model_copy(update={"mcp_transport": transport})
    with open_runner(settings=settings) as (runner, persistence):
        view = runner.start(EVENTS["EV-0009"])
        [sent] = persistence.store.outbox(view.thread_id)
        request = NotifyCustomerInput(
            request_id=view.thread_id, shipment_id=sent.shipment_id, message=sent.message
        )
        tools = _graph_tools(http_settings, transport)
        try:
            again = tools.notify(request)
            other = tools.notify(request.model_copy(update={"message": "Other"}))
        finally:
            tools.close()
        assert isinstance(again, NotificationReceipt)
        assert again.queued_at == sent.queued_at
        assert isinstance(other, ToolError)
        assert other.error == "unauthorized"
        assert persistence.store.outbox(view.thread_id) == [sent]


@pytest.mark.parametrize("transport", ["stdio", "http"])
async def test_a_token_works_once(http_settings: Settings, transport: str) -> None:
    with open_runner(settings=http_settings) as (runner, persistence):
        view = await anyio.to_thread.run_sync(runner.start, EVENTS["EV-0009"])
        [sent] = persistence.store.outbox(view.thread_id)
    message = {
        "request_id": view.thread_id,
        "shipment_id": sent.shipment_id,
        "message": sent.message,
    }
    grant = ActionGrant(run_id=view.thread_id, shipment_id=sent.shipment_id)
    token = open_issuer(http_settings).action_token(grant)
    for expected in (None, "already used"):
        # note: a new session each time, so the server can't just remember it
        opened = (
            stdio_session(http_settings, token=token)
            if transport == "stdio"
            else http_session(http_settings, token)
        )
        async with opened as client:
            answer = await client.call_tool("notify_customer", message)
        if expected is None:
            assert not answer.is_error
        else:
            assert expected in error_of(answer).message


def test_a_killed_server_is_started_again(http_settings: Settings) -> None:
    tools = _graph_tools(http_settings, "stdio")
    try:
        before = tools.lookup("get_shipment_history", {"shipment_id": "SH-0001"})
        servers = [
            p
            for p in psutil.Process().children(recursive=True)
            if "app.mcp_server.main" in p.cmdline()
        ]
        assert servers
        for process in servers:
            process.kill()
        assert tools.lookup("get_shipment_history", {"shipment_id": "SH-0001"}) == before
        assert isinstance(before, ShipmentHistory)
    finally:
        tools.close()


def test_a_server_that_is_down_is_an_error_the_model_can_read(http_settings: Settings) -> None:
    nobody = http_settings.model_copy(update={"mcp_http_url": "http://127.0.0.1:9/mcp"})
    tools = McpTools(nobody)
    outcome = tools.lookup("get_shipment_history", {"shipment_id": "SH-0001"})
    tools.close()
    assert isinstance(outcome, ToolError)
    assert (outcome.error, outcome.retryable) == ("upstream_unavailable", True)


def test_secrets_stay_out_of_git_and_the_printed_token_is_a_plain_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert Settings.model_fields["mcp_auth_dir"].default.parts[0] == "data"
    monkeypatch.setenv("MCP_AUTH_DIR", str(tmp_path / "keys"))
    assert server_main(["--print-token"]) == 0
    token = capsys.readouterr().out.strip()
    claims = jwt.decode(token, options={"verify_signature": False})
    assert (claims["sub"], claims["scope"]) == ("client", "events:ingest shipments:read")


@pytest.mark.parametrize("transport", ["stdio", "http"])
def test_the_server_joins_the_trace_of_the_caller(
    http_settings: Settings, transport: Literal["stdio", "http"], tmp_path: Path
) -> None:
    settings = http_settings.model_copy(
        update={"mcp_transport": transport, "trace_jsonl_path": tmp_path / "traces.jsonl"}
    )
    with tracing(settings), open_runner(settings=settings) as (runner, _):
        view = runner.start(EVENTS["EV-0003"])
    found = show_trace.read_spans(settings.trace_jsonl_path)
    served = [s for s in found if s["name"] == "tools/call get_shipment_history"]
    assert len(served) == 1
    assert show_trace.trace_id(served[0]) == view.trace_id
    # note: sent and received are both in the trace, so it shows on which side a value changed
    for tool in ("get_shipment_history", "check_customs_calendar"):
        [sent, *_] = [s for s in found if s["name"] == f"MCP send tools/call {tool}"]
        [got] = [s for s in found if s["parent_id"] == sent["context"]["span_id"]]
        key = "gen_ai.tool.call.arguments"
        assert sent["attributes"][key] == got["attributes"][key]
    others = [s for s in found if s["name"].startswith(("MCP send server", "MCP send tools/list"))]
    assert others and not any("gen_ai.tool.call.arguments" in s["attributes"] for s in others)
