import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from anthropic import Anthropic, APIStatusError, AsyncAnthropic
from pydantic import SecretStr, ValidationError
from shipdesk_core import benchmark, metering
from shipdesk_core.benchmark import CASES, find_problems, label, metered_client, open_ledger
from shipdesk_core.llm import get_async_client, get_client
from shipdesk_core.metering import (
    LIVE_BUDGET,
    MOCK_REASON,
    RED_TEAM,
    WORST_REQUEST_USD,
    BudgetExceeded,
    CallRecord,
    Ledger,
    Meter,
    MissingReason,
    Part,
    Purpose,
    SessionMeter,
    SessionTotal,
    cost_usd,
    live_meter,
    open_live_ledger,
)
from shipdesk_core.paths import repo_root
from shipdesk_core.settings import Settings

WHY = Purpose(
    run_name="check", run_reason="Checks that the meter logs everything", case="EV-0002", round=2
)
LIVE = Settings(llm_mode="live", anthropic_api_key=SecretStr("secret-key"))


def ledger(tmp_path: Path, requests: int = 2, usd: float = 1.0) -> Ledger:
    return Ledger(tmp_path / "calls.jsonl", max_requests=requests, max_usd=usd)


def ask(client: Anthropic) -> None:
    messages = [{"role": "user", "content": "EV-0002"}]
    client.messages.create(model="claude-haiku-5-5", max_tokens=10, messages=messages)  # type: ignore[arg-type]


def test_the_limit_holds_across_clients_and_restarts(tmp_path: Path) -> None:
    for _ in range(2):
        # note: a new ledger on the same file, like a new process
        ask(metered_client(Settings(), ledger(tmp_path), "r", "x", WHY))
    late = ledger(tmp_path)
    with pytest.raises(BudgetExceeded):
        ask(metered_client(Settings(), late, "r", "x", WHY))
    assert [(r.number, r.result) for r in late.records] == [
        (1, "ok"),
        (2, "ok"),
        (None, "refused"),
    ]
    assert len(late.sent_since(0)) == late.requests == 2


def test_mock_runs_have_no_limit_and_leave_the_live_ledger_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(benchmark, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(metering, "LIVE_BUDGET", LIVE_BUDGET.model_copy(update={"max_requests": 2}))
    mock = Settings(llm_mode="mock")
    for _ in range(4):
        # note: a new ledger every time, the saved count is what used to block mock mode
        ask(metered_client(mock, open_ledger(mock), "r", "x", WHY))
    assert len(open_ledger(mock).records) == 4
    assert not metering.LIVE_LOG.exists()
    live = open_ledger(Settings(llm_mode="live", anthropic_api_key="x"))
    assert [live.reserve(), live.reserve()] == [1, 2]
    with pytest.raises(BudgetExceeded):
        live.reserve()


def test_the_dollar_limit_leaves_room_for_the_last_request(tmp_path: Path) -> None:
    book = ledger(tmp_path, requests=100, usd=0.10)
    spent = CallRecord.model_validate(
        {
            "number": 1,
            "sent_at": "2026-12-27T00:00:00Z",
            "mode": "live",
            "provider": "anthropic",
            "model": "claude-haiku-5-5",
            "run_id": "r",
            "role": "x",
            "cost_usd": 0.10 - WORST_REQUEST_USD + 0.0001,
        }
    )
    book.add(spent)
    with pytest.raises(BudgetExceeded):
        book.reserve()


def test_cached_tokens_have_their_own_price() -> None:
    million = 1_000_000
    assert cost_usd("claude-haiku-5-5", million, million) == 0.6
    assert cost_usd("claude-haiku-5-5", 0, 0, million, million) == 0.135


def test_only_the_approved_model_may_run_live(tmp_path: Path) -> None:
    settings = Settings(llm_mode="live", anthropic_api_key="x", model_strong="claude-sonnet-5-5")
    with pytest.raises(ValueError, match="only claude-haiku-5-5"):
        metered_client(settings, ledger(tmp_path), "r", "x", WHY)


def test_a_wrong_answer_is_named() -> None:
    wrong = label(CASES[0]).model_copy(update={"recommended_action": "escalate_carrier"})
    assert find_problems(CASES[0], wrong) == [
        "recommended_action: escalate_carrier, expected no_action"
    ]
    assert find_problems(CASES[0], None) == ["no result"]


ANSWER = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "claude-haiku-5-5",
    "content": [{"type": "text", "text": "the model's answer"}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 1000, "output_tokens": 100, "cache_read_input_tokens": 500},
}
Handler = Callable[[httpx2.Request], httpx2.Response]


class Wire:
    """Stands in for the network and counts what really leaves."""

    def __init__(self, *statuses: int) -> None:
        self.statuses = list(statuses)
        self.sent = 0

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.sent += 1
        status = self.statuses.pop(0) if self.statuses else 200
        error = {"type": "error", "error": {"type": "api_error", "message": "x"}}
        return httpx2.Response(status, json=ANSWER if status == 200 else error)


def live_client(wire: Handler, purpose: Any = WHY, retries: int = 0) -> Anthropic:
    meter = Meter(open_live_ledger(), mode="live", run_id="r", role="specialist", purpose=purpose)
    client = get_client(LIVE, meter)
    assert isinstance(client, Anthropic)
    http = httpx2.Client(transport=httpx2.MockTransport(wire))
    return client.with_options(http_client=http, max_retries=retries)


def logged() -> list[CallRecord]:
    lines = metering.LIVE_LOG.read_text(encoding="utf-8").splitlines()
    return [CallRecord.model_validate_json(line) for line in lines]


def test_every_detail_of_a_live_request_is_logged() -> None:
    client = live_client(Wire())
    ask(client)
    ask(client)
    first, second = logged()
    assert (first.phase, first.run_name, first.case, first.round) == ("10", "check", "EV-0002", 2)
    assert (first.step, first.turn, second.turn) == ("triage turn", 1, 2)
    assert (first.provider, first.model, first.login) == (
        "anthropic",
        "claude-haiku-5-5",
        "api_key",
    )
    assert (first.input_tokens, first.output_tokens, first.cache_read_tokens) == (1000, 100, 500)
    assert first.cost_usd == cost_usd("claude-haiku-5-5", 1000, 100, 0, 500) > 0
    assert (first.phase_usd, second.phase_usd) == (first.cost_usd, 2 * first.cost_usd)
    assert first.result == "ok"
    assert first.run_reason == WHY.run_reason
    assert (first.reason, second.reason) == WHY.reasons
    text = metering.LIVE_LOG.read_text(encoding="utf-8")
    for private in ("secret-key", "the model's answer", '"content"'):
        assert private not in text


@pytest.mark.parametrize("reason", ["", "   ", "needed", "because we need it"])
def test_a_request_without_a_reason_is_never_sent(reason: str) -> None:
    fields = {"run_name": "x", "case": "EV-0002"}
    for wrong in ({"run_reason": reason}, {"run_reason": WHY.run_reason, "reasons": (reason,)}):
        with pytest.raises(ValidationError):
            Purpose(**fields, **wrong)  # type: ignore[arg-type]
    wire = Wire()
    client = live_client(wire, lambda: Purpose(run_name="x", run_reason=reason, case="EV-0002"))
    with pytest.raises(MissingReason):
        ask(client)
    assert wire.sent == 0


def test_the_reason_for_mock_runs_does_not_work_live() -> None:
    wire = Wire()
    purpose = WHY.model_copy(update={"run_reason": MOCK_REASON})
    with pytest.raises(MissingReason):
        ask(live_client(wire, purpose))
    assert wire.sent == 0
    with pytest.raises(MissingReason):
        SessionMeter(open_live_ledger(), model="m", run_id="r", purpose=purpose)


def test_there_is_no_live_client_without_a_meter() -> None:
    for make in (get_client, get_async_client):
        with pytest.raises(MissingReason):
            make(LIVE)
    assert live_meter(Settings(), WHY, run_id="r") is None


def test_only_the_factory_builds_clients() -> None:
    """A client made somewhere else would send requests nobody logs."""
    allowed = {
        "packages/core/src/shipdesk_core/llm.py": {"client"},
        "weeks/week1/sdk_agent/triage_agent.py": {"session"},
    }
    patterns = {
        "client": r"(?<!Mock)(?<!isinstance\()\b(?:Async)?Anthropic\(",
        "session": r"\bquery\(prompt|ClaudeSDKClient\(",
        "http": r"api\.anthropic\.com/|messages\?beta",
    }
    root = repo_root()
    for folder in ("app", "evals", "observability", "packages", "scripts", "weeks"):
        for path in (root / folder).rglob("*.*"):
            if path.suffix not in (".py", ".ts") or {".venv", "node_modules"} & set(path.parts):
                continue
            name = path.relative_to(root).as_posix()
            if "/tests/" in name:
                continue
            text = path.read_text(encoding="utf-8")
            found = {kind for kind, pattern in patterns.items() if re.search(pattern, text)}
            assert found <= allowed.get(name, set()), name


def test_the_red_team_limit_holds_for_every_client(monkeypatch: pytest.MonkeyPatch) -> None:
    small = LIVE_BUDGET.model_copy(update={"parts": {RED_TEAM: Part(max_requests=2, max_usd=1)}})
    monkeypatch.setattr(metering, "LIVE_BUDGET", small)
    attack = WHY.model_copy(update={"run_name": RED_TEAM})
    for _ in range(2):
        ask(live_client(Wire(), attack))
    wire = Wire()
    with pytest.raises(Exception, match="redteam stopped before request 3"):
        ask(live_client(wire, attack))
    assert logged()[-1].result == "refused"
    ask(live_client(Wire()))


def test_every_retry_is_logged_with_its_own_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _: None)
    ask(live_client(Wire(529, 200), retries=1))
    failed, ok = logged()
    assert (failed.result, failed.status, failed.reason) == ("failed", 529, WHY.reasons[0])
    assert (ok.result, ok.reason) == ("ok", "Retry, the previous request failed with 529.")
    assert ok.turn == 1


def test_a_request_without_an_answer_is_logged_as_failed() -> None:
    def broken(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no network")

    with pytest.raises(Exception, match="onnection"):
        ask(live_client(broken))
    assert [(r.result, r.status) for r in logged()] == [("failed", None)]


def test_the_limit_is_for_all_live_runs_of_the_phase(monkeypatch: pytest.MonkeyPatch) -> None:
    small = LIVE_BUDGET.model_copy(update={"max_requests": 2})
    monkeypatch.setattr(metering, "LIVE_BUDGET", small)
    wire = Wire(500)
    with pytest.raises(APIStatusError):
        ask(live_client(wire))
    ask(live_client(wire))
    with pytest.raises(BudgetExceeded):
        ask(live_client(wire))
    assert wire.sent == 2
    assert [r.result for r in logged()] == ["failed", "ok", "refused"]
    # note: a new phase starts with its own limit in the same file
    monkeypatch.setattr(metering, "LIVE_BUDGET", small.model_copy(update={"phase": "11"}))
    ask(live_client(wire))
    assert logged()[-1].number == 1


def test_a_request_we_can_not_price_or_read_is_not_sent() -> None:
    wire = Wire()
    messages: Any = [{"role": "user", "content": "x"}]
    with pytest.raises(ValueError, match="no price"):
        live_client(wire).messages.create(model="unknown", max_tokens=1, messages=messages)
    with pytest.raises(ValueError, match="streamed"):
        live_client(wire).messages.create(
            model="claude-haiku-5-5", max_tokens=1, messages=messages, stream=True
        )
    assert wire.sent == 0


async def test_the_async_client_is_logged_too() -> None:
    meter = live_meter(LIVE, WHY, run_id="r")
    client = get_async_client(LIVE, meter)
    assert isinstance(client, AsyncAnthropic)
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(Wire()))
    messages: Any = [{"role": "user", "content": "x"}]
    await client.with_options(http_client=http).messages.create(
        model="claude-haiku-5-5", max_tokens=10, messages=messages
    )
    assert [(r.result, r.input_tokens) for r in logged()] == [("ok", 1000)]


def test_a_subscription_session_has_its_own_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    six = LIVE_BUDGET.model_copy(update={"subscription_requests": 6})
    monkeypatch.setattr(metering, "LIVE_BUDGET", six)
    ask(live_client(Wire()))
    total = SessionTotal(
        requests=2,
        input_tokens=5,
        cache_write_tokens=0,
        cache_read_tokens=0,
        output_tokens=7,
        cost_usd=0.5,
    )
    for left in (6, 4, 2):
        book = open_live_ledger("subscription")
        meter = SessionMeter(book, model="claude-haiku-5-5", run_id="s", purpose=WHY)
        assert meter.room(8) == left
        for message_id in ("a", "a", "b"):
            meter.on_reply(message_id)
        meter.close(total)
    meter = SessionMeter(
        open_live_ledger("subscription"), model="claude-haiku-5-5", run_id="s", purpose=WHY
    )
    with pytest.raises(BudgetExceeded):
        meter.room(8)
    rows = [json.loads(line) for line in metering.LIVE_LOG.read_text("utf-8").splitlines()]
    assert [r["login"] for r in rows] == ["api_key", *["subscription"] * 7]
    assert rows[-1]["result"] == "refused"
    # note: the api credit is not touched by it
    assert open_live_ledger().requests == 1
    assert open_live_ledger().spent_usd < 0.01
