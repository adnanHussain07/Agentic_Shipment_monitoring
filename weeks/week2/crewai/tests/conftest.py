import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

# note: before anything imports the settings. a live .env must not make the tests spend money
os.environ.update(LLM_MODE="mock", LLM_PROVIDER="anthropic")

import pytest
import quiet  # noqa: F401
from llm import CoreLLM, crew_mock, make_llm
from shipdesk_core.benchmark import metered_client
from shipdesk_core.metering import MOCK_REASON, Ledger, Purpose
from shipdesk_core.settings import Settings


class Desk:
    """Builds metered mock models and keeps every request they got."""

    def __init__(self, folder: Path) -> None:
        self.db = folder / "flow.db"
        self.ledger = Ledger(folder / "calls.jsonl", max_requests=100, max_usd=1.0)
        self.requests: list[tuple[str, dict[str, Any]]] = []

    @property
    def roles(self) -> list[str]:
        return list(dict.fromkeys(role for role, _ in self.requests))

    def make(self, role: str) -> CoreLLM:
        mock = crew_mock()
        answer: Callable[..., Any] = mock.messages.create

        def create(**request: Any) -> Any:
            self.requests.append((role, request))
            return answer(**request)

        mock.messages.create = create  # type: ignore[method-assign]
        settings = Settings()
        why = Purpose(run_name="test", run_reason=MOCK_REASON, case="test")
        client = metered_client(settings, self.ledger, "test", role, why, mock)
        return make_llm(client, settings)


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)
