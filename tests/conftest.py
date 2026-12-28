from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _mock_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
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
    # note: no test sends traces, unless it starts its own receiver
    monkeypatch.setenv("TRACE_EXPORT", "none")
    monkeypatch.setenv("TRACE_JSONL_PATH", str(tmp_path / "traces.jsonl"))
    monkeypatch.setenv("CAPTURE_TOOL_IO", "redacted")
    # note: a test gets its own signing key, never the developer's
    monkeypatch.setenv("MCP_TRANSPORT", "stdio")
    monkeypatch.setenv("MCP_AUTH_DIR", str(tmp_path / "mcp_auth"))
