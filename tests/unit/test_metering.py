from pathlib import Path

import pytest
from anthropic import Anthropic
from shipdesk_core import benchmark
from shipdesk_core.benchmark import CASES, find_problems, label, metered_client, open_ledger
from shipdesk_core.metering import (
    WORST_REQUEST_USD,
    BudgetExceeded,
    CallRecord,
    Ledger,
    cost_usd,
)
from shipdesk_core.settings import Settings


def ledger(tmp_path: Path, requests: int = 2, usd: float = 1.0) -> Ledger:
    return Ledger(tmp_path / "calls.jsonl", max_requests=requests, max_usd=usd)


def ask(client: Anthropic) -> None:
    messages = [{"role": "user", "content": "EV-0002"}]
    client.messages.create(model="claude-haiku-5-5", max_tokens=10, messages=messages)  # type: ignore[arg-type]


def test_the_limit_holds_across_clients_and_restarts(tmp_path: Path) -> None:
    for _ in range(2):
        # note: a new ledger on the same file, like a new process
        ask(metered_client(Settings(), ledger(tmp_path), "r", "x"))
    late = ledger(tmp_path)
    with pytest.raises(BudgetExceeded):
        ask(metered_client(Settings(), late, "r", "x"))
    assert [r.number for r in late.records] == [1, 2]


def test_mock_runs_have_no_limit_and_leave_the_live_ledger_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(benchmark, "RESULTS", tmp_path / "live")
    monkeypatch.setattr(benchmark, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(benchmark, "MAX_REQUESTS", 2)
    mock = Settings(llm_mode="mock")
    for _ in range(4):
        # note: a new ledger every time, the saved count is what used to block mock mode
        ask(metered_client(mock, open_ledger(mock), "r", "x"))
    assert len(open_ledger(mock).records) == 4
    assert not (tmp_path / "live").exists()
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
        metered_client(settings, ledger(tmp_path), "r", "x")


def test_a_wrong_answer_is_named() -> None:
    wrong = label(CASES[0]).model_copy(update={"recommended_action": "escalate_carrier"})
    assert find_problems(CASES[0], wrong) == [
        "recommended_action: escalate_carrier, expected no_action"
    ]
    assert find_problems(CASES[0], None) == ["no result"]
