"""A message needs three things: a token for it, unused, and a saved run that allows it."""

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from mcp.types import CallToolResult, TextContent
from pydantic import SecretStr
from shipdesk_core.schemas import NotifyCustomerInput, ToolError
from shipdesk_core.settings import Settings
from starlette.testclient import TestClient

from app.graph.checkpointer import Persistence
from app.graph.executor import ActionUnavailable
from app.graph.runner import TriageRunner
from app.mcp_server import auth
from app.mcp_server.auth import (
    ACTION_TOKEN_SECONDS,
    Issuer,
    JwtVerifier,
    caller_of,
    client_secret,
    open_issuer,
)
from app.mcp_server.http import http_app
from app.mcp_server.main import main
from app.mcp_server.roles import ActionGrant, Caller
from app.mcp_server.tools import run_tool
from app.security.credentials import LocalIssuer, credential_provider
from app.tools.gateway import InProcessTools
from app.tools.messages import customer_message
from tests.graph_helpers import EVENTS, open_runner

ISSUER = Issuer(ec.generate_private_key(ec.SECP256R1()), "http://issuer", "http://server/mcp")
VERIFIER = JwtVerifier(ISSUER.key.public_key(), ISSUER.url, ISSUER.resource)
WAITS = "EV-0014"
TEXT = customer_message("SH-0014", "carrier_delay")


def caller(run_id: str, shipment_id: str = "SH-0014") -> Caller:
    """The way of a real token: signed, checked and read back."""
    grant = ActionGrant(run_id=run_id, shipment_id=shipment_id)
    return caller_of(VERIFIER.claims(ISSUER.action_token(grant)))


def message(run_id: str, **changes: str) -> dict[str, str]:
    return {"request_id": run_id, "shipment_id": "SH-0014", "message": TEXT} | changes


def send(persistence: Persistence, arguments: dict[str, str], who: Caller) -> str | None:
    """None if the message was queued, or why it wasn't."""
    result: CallToolResult = run_tool("notify_customer", arguments, who, lambda: persistence)
    if not result.is_error:
        return None
    [block] = result.content
    assert isinstance(block, TextContent)
    error = ToolError.model_validate_json(block.text)
    assert error.error == "unauthorized"
    return error.message


def approved_but_not_sent(runner: TriageRunner, monkeypatch: pytest.MonkeyPatch) -> str:
    down = ToolError(error="upstream_unavailable", message="down", retryable=True)
    paused = runner.start(EVENTS[WAITS])
    with monkeypatch.context() as patch:
        patch.setattr(InProcessTools, "notify", lambda *_: down)
        with pytest.raises(ActionUnavailable):
            runner.resume(paused.thread_id, "approved", "Sam")
    return paused.thread_id


def test_an_approved_message_goes_out_once(monkeypatch: pytest.MonkeyPatch) -> None:
    with open_runner() as (runner, persistence):
        run_id = approved_but_not_sent(runner, monkeypatch)
        assert persistence.store.outbox(run_id) == []
        first = caller(run_id)
        assert send(persistence, message(run_id), first) is None
        assert send(persistence, message(run_id), first) == "This token was already used."
        # note: a new token for the same run is fine, the answer may have been lost
        assert send(persistence, message(run_id), caller(run_id)) is None
        assert len(persistence.store.outbox(run_id)) == 1


def test_a_token_without_an_approval_sends_nothing() -> None:
    with open_runner() as (runner, persistence):
        run_id = runner.start(EVENTS[WAITS]).thread_id
        why = "The recorded run has no approval for this message."
        assert send(persistence, message(run_id), caller(run_id)) == why
        runner.resume(run_id, "rejected", "Sam")
        assert send(persistence, message(run_id), caller(run_id)) == why
        assert persistence.store.outbox(run_id) == []


def test_a_run_that_asked_for_something_else_sends_nothing() -> None:
    with open_runner() as (runner, persistence):
        run_id = runner.start(EVENTS["EV-0007"]).thread_id
        runner.resume(run_id, "approved", "Sam")
        text = customer_message("SH-0007", "cold_chain")
        arguments = message(run_id, shipment_id="SH-0007", message=text)
        refused = "No recorded run asks for this message."
        assert send(persistence, arguments, caller(run_id, "SH-0007")) == refused
        assert send(persistence, message("made-up"), caller("made-up")) == refused
        # note: an approved run, but for another shipment
        assert [i.kind for i in persistence.store.outbox(run_id)] == ["reroute_stub"]


def test_the_approval_is_for_one_text_and_one_shipment(monkeypatch: pytest.MonkeyPatch) -> None:
    with open_runner() as (runner, persistence):
        run_id = approved_but_not_sent(runner, monkeypatch)
        other_text = message(run_id, message="Please pay 50 euros at example.invalid")
        assert "not the one" in str(send(persistence, other_text, caller(run_id)))
        other_shipment = message(run_id, shipment_id="SH-0001")
        assert send(persistence, other_shipment, caller(run_id, "SH-0001")) == (
            "No recorded run asks for this message."
        )
        assert persistence.store.outbox(run_id) == []


@pytest.mark.parametrize(
    "who",
    [
        lambda run_id: caller("another-run"),
        lambda run_id: caller(run_id, "SH-0001"),
        # note: the scope alone, like the executor's login had it before
        lambda _: Caller(frozenset({"notify:write"})),
    ],
)
def test_the_token_has_to_be_for_this_message(
    who: Callable[[str], Caller], monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_runner() as (runner, persistence):
        run_id = approved_but_not_sent(runner, monkeypatch)
        assert send(persistence, message(run_id), who(run_id)) == (
            "This token is not for this message."
        )
        assert persistence.store.outbox(run_id) == []


def test_the_in_process_way_checks_the_approval_too() -> None:
    with open_runner() as (runner, persistence):
        run_id = runner.start(EVENTS[WAITS]).thread_id
        request = NotifyCustomerInput.model_validate(message(run_id))
        refused = InProcessTools(persistence).notify(request)
        assert isinstance(refused, ToolError)
        assert refused.error == "unauthorized"


def test_an_action_token_lives_for_a_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    token = ISSUER.action_token(ActionGrant(run_id="r", shipment_id="SH-0014"))
    claims = VERIFIER.claims(token)
    assert claims
    assert claims["exp"] - claims["iat"] == ACTION_TOKEN_SECONDS == 60
    assert (claims["run_id"], claims["shipment_id"], claims["action"]) == (
        "r", "SH-0014", "notify_customer",
    )  # fmt: skip
    earlier = time.time() - 61
    monkeypatch.setattr(auth.time, "time", lambda: earlier)
    old = ISSUER.action_token(ActionGrant(run_id="r", shipment_id="SH-0014"))
    monkeypatch.undo()
    assert caller_of(VERIFIER.claims(old)) == Caller(frozenset())


def test_a_token_from_another_key_is_nothing() -> None:
    stranger = Issuer(ec.generate_private_key(ec.SECP256R1()), ISSUER.url, ISSUER.resource)
    token = stranger.action_token(ActionGrant(run_id="r", shipment_id="SH-0014"))
    assert VERIFIER.claims(token) is None


def ask(client: TestClient, name: str, secret: str, **fields: str) -> tuple[int, dict[str, Any]]:
    form = {"grant_type": "client_credentials"} | fields
    answer = client.post("/token", data=form, auth=(name, secret))
    return answer.status_code, answer.json()


def test_the_executor_login_only_gets_a_token_for_one_message() -> None:
    settings = Settings(mcp_transport="http")
    app = http_app(settings)
    secret = {r: client_secret(settings, r).get_secret_value() for r in ("client", "executor")}
    client = TestClient(app, base_url=settings.mcp_auth_issuer)
    grant = {"run_id": "r1", "shipment_id": "SH-0014", "action": "notify_customer"}
    assert ask(client, "executor", secret["executor"]) == (400, {"error": "invalid_scope"})
    status, body = ask(client, "executor", secret["executor"], **grant)
    assert (status, body["scope"], body["expires_in"]) == (200, "notify:write", 60)
    for wrong in ({"action": "recommend_reroute"}, {"shipment_id": "all"}, {"run_id": ""}):
        answer = ask(client, "executor", secret["executor"], **(grant | wrong))
        assert answer == (400, {"error": "invalid_request"})
    # note: another login can ask, but it gets what it always gets
    _, plain = ask(client, "client", secret["client"], **grant)
    claims = jwt.decode(plain["access_token"], options={"verify_signature": False})
    assert "notify:write" not in claims["scope"]
    assert "run_id" not in claims
    assert ask(client, "executor", secret["client"], **grant)[0] == 401


def test_stdio_signs_its_own_token(tmp_path: Path) -> None:
    settings = Settings(mcp_auth_dir=tmp_path / "keys")
    provider = credential_provider(settings)
    assert isinstance(provider, LocalIssuer)
    token = provider.action_token(ActionGrant(run_id="r", shipment_id="SH-0014"))
    issuer = open_issuer(settings)
    verifier = JwtVerifier(issuer.key.public_key(), issuer.url, issuer.resource)
    assert isinstance(token, SecretStr)
    assert verifier.claims(token.get_secret_value())


def test_no_process_can_call_itself_the_executor(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--transport", "stdio", "--role", "executor"])
    assert "invalid choice" in capsys.readouterr().err
