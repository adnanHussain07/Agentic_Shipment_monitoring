from pathlib import Path

import pytest
from shipdesk_core import metering


@pytest.fixture(autouse=True)
def _mock_mode(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # note: only a test that really spends money may write to the real log
    if request.node.get_closest_marker("live") is None:
        monkeypatch.setattr(metering, "LIVE_LOG", tmp_path / "live_calls" / "calls.jsonl")
    # note: env vars win over .env, so a live .env can't make the tests spend money
    monkeypatch.setenv("LLM_MODE", "mock")
    # note: same for these, a developer may keep them set to something else
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("SDK_AUTH", "subscription")
    # note: deepeval sends usage data and reads .env unless told not to
    monkeypatch.setenv("DEEPEVAL_TELEMETRY_OPT_OUT", "1")
    monkeypatch.setenv("DEEPEVAL_DISABLE_DOTENV", "1")
    # note: no test may reach the dev database. integration tests set their own url
    monkeypatch.setenv("CHECKPOINTER_BACKEND", "memory")
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@unit-tests.invalid/none_test")
    monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "shipdesk.sqlite"))
    # note: tests start the same shipment again and again. the tests of the limit set their own
    monkeypatch.setenv("MAX_RUNS_PER_SHIPMENT_PER_HOUR", "1000")
    # note: no test sends traces, unless it starts its own receiver
    monkeypatch.setenv("TRACE_EXPORT", "none")
    monkeypatch.setenv("TRACE_JSONL_PATH", str(tmp_path / "traces.jsonl"))
    monkeypatch.setenv("CAPTURE_TOOL_IO", "redacted")
    # note: a test gets its own signing key, never the developer's
    monkeypatch.setenv("MCP_TRANSPORT", "stdio")
    monkeypatch.setenv("MCP_AUTH_DIR", str(tmp_path / "mcp_auth"))
