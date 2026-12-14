import pytest


@pytest.fixture(autouse=True)
def _mock_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    # note: env vars win over .env, so a live .env can't make the tests spend money
    monkeypatch.setenv("LLM_MODE", "mock")
