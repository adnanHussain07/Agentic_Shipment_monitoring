import pytest


@pytest.fixture(autouse=True)
def _mock_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    # note: env vars win over .env, so a live .env can't make the tests spend money
    monkeypatch.setenv("LLM_MODE", "mock")
    # note: same for these, a developer may keep them set to something else
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("SDK_AUTH", "subscription")
    # note: no test may reach the dev database. integration tests set their own url
    monkeypatch.setenv("CHECKPOINTER_BACKEND", "memory")
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@unit-tests.invalid/none_test")
