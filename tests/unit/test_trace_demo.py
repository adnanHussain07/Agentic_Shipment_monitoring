"""Investigating a trace? Don't read this file, it contains the answer."""

import json
from pathlib import Path

import pytest

from observability import inject_bug_demo as demo
from observability import show_trace


def run(out: Path, monkeypatch: pytest.MonkeyPatch, flag: str) -> str:
    monkeypatch.setenv("INJECT_BUG", flag)
    # note: only --live may start a paid run
    monkeypatch.setenv("LLM_MODE", "live")
    assert demo.main(["--out", str(out)]) == 0
    return out.read_text(encoding="utf-8")


def test_the_bug_changes_the_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    buggy = run(tmp_path / "a.jsonl", monkeypatch, "1")
    healthy = run(tmp_path / "b.jsonl", monkeypatch, "0")
    assert '"shipdesk.triage.recommended_action": "no_action"' in buggy
    assert '"shipdesk.triage.recommended_action": "escalate_carrier"' in healthy
    for word in ("bug", "wrong", "demo", "fault", "planted"):
        assert word not in buggy.lower()
    # note: the agent asked for one country and our own client sent another
    [asked, sent, received] = [
        next(
            json.loads(s["attributes"]["gen_ai.tool.call.arguments"])["country_code"]
            for s in show_trace.read_spans(tmp_path / "a.jsonl")
            if s["name"] == f"{name} check_customs_calendar"
        )
        for name in ("execute_tool", "MCP send tools/call", "tools/call")
    ]
    assert (asked, sent, received) == ("NL", "CN", "CN")
    assert len({show_trace.trace_id(s) for s in show_trace.read_spans(tmp_path / "a.jsonl")}) == 1
