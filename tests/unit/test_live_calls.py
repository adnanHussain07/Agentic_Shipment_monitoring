"""docs/LIVE_CALLS.md has to show what was sent, nothing more and nothing invented."""

from pathlib import Path

import pytest
from shipdesk_core import metering
from shipdesk_core.paths import repo_root

from scripts import live_calls
from scripts.live_calls import Row, Spent, add_up, differences, from_rows, read_spend_log, render

BASE = {"phase": "09", "run_name": "before", "provider": "anthropic", "login": "api_key"}
FULL = {"input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 5, "cost_usd": 0.001}
REAL_LOG = repo_root() / "docs" / "live_calls" / "calls.jsonl"


def row(**fields: object) -> Row:
    return Row.model_validate(BASE | {"result": "ok"} | fields)


def test_the_page_is_current_and_agrees_with_the_spend_log(monkeypatch: pytest.MonkeyPatch) -> None:
    # note: after a live run, update the spend log and run `uv run poe live-calls`
    monkeypatch.setattr(metering, "LIVE_LOG", REAL_LOG)
    assert live_calls.main(["--check"]) == 0


def test_a_total_with_a_missing_part_is_not_recorded() -> None:
    assert add_up([row(**FULL), row(**FULL)]).cost_usd == 0.002
    assert add_up([row(**FULL), row()]).cost_usd is None
    session = {"requests": 2, "input_tokens": 9, "output_tokens": 3, "cost_usd": 0.5}
    total = add_up([row(), row(session=session)])
    assert (total.requests, total.input_tokens, total.cost_usd) == (2, 9, 0.5)
    assert add_up([row(session={})]).requests is None


def test_a_refused_request_is_listed_but_not_counted() -> None:
    rows = [row(**FULL, reason="first"), row(result="refused", reason="second")]
    assert add_up(rows).requests == 1
    text = render(rows, {})
    assert "refused by the limit" in text and "second" in text


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({}, None),
        ({"requests": 3}, "requests is 2 in the log and 3"),
        ({"tokens_in": 211}, "tokens_in is 210"),
        ({"tokens_out": 1}, "tokens_out is 20"),
        ({"usd": 0.0022}, "$0.002000 in the log and $0.0022"),
    ],
)
def test_a_difference_with_the_spend_log_is_shown(
    change: dict[str, float], problem: str | None
) -> None:
    right = {"requests": 2, "tokens_in": 210, "tokens_out": 20, "usd": 0.002, "lines": 1}
    book = {("09", True): Spent.model_validate(right | change)}
    found = differences(from_rows([row(**FULL), row(**FULL)]), book)
    assert (problem is None and found == []) or (problem and problem in found[0])


def test_the_spend_log_is_read_per_phase_and_login() -> None:
    text = (
        "## Live-spend log\n\n| Date | Phase |\n|---|---|\n"
        "| 2026-12-29 | 09 | anthropic (API key) | `m` | 12 | 1,200 / 30 | 0.0100 | Why |\n"
        "| 2026-12-29 | 09 | anthropic (subscription) | `m` | 3 | 5 / 6 | 0.0013, free | Why |\n"
        "\n## Next\n\n| 2026-12-29 | 09 | anthropic (API key) | `m` | 99 | 1 / 1 | 9 | No |\n"
    )
    spent = read_spend_log(text)
    assert spent["09", True] == Spent(requests=12, tokens_in=1200, tokens_out=30, usd=0.01, lines=1)
    assert spent["09", False].requests == 3


def test_an_old_page_fails_the_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(metering, "LIVE_LOG", REAL_LOG)
    monkeypatch.setattr(live_calls, "OUT", tmp_path / "LIVE_CALLS.md")
    assert live_calls.main(["--check"]) == 1
    assert live_calls.main([]) == 0
    assert live_calls.main(["--check"]) == 0
