"""The runner saves the runs first. Without it, every case runs here in mock mode."""

import os
from pathlib import Path

import pytest
from shipdesk_core.metering import Ledger
from shipdesk_core.settings import Settings

from evals.cases import selected_cases
from evals.record import EvalRun, load_runs, run_event

# note: before anything imports deepeval. no usage data, and it must not read our .env
os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "1"
os.environ["DEEPEVAL_DISABLE_DOTENV"] = "1"

SAVED = os.environ.get("EVAL_USE_SAVED_RUNS") == "1"
if not SAVED:
    # note: a live .env can't make a plain pytest call spend money
    os.environ["LLM_MODE"] = "mock"


@pytest.fixture(scope="session")
def runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[EvalRun]]:
    if SAVED:
        found: dict[str, list[EvalRun]] = {}
        for run in load_runs(Settings().llm_mode):
            found.setdefault(run.event_id, []).append(run)
        return found
    path: Path = tmp_path_factory.mktemp("runs") / "calls.jsonl"
    ledger = Ledger(path, max_requests=1_000, max_usd=float("inf"))
    settings = Settings(checkpointer_backend="memory", llm_provider="anthropic")
    return {e: [run_event(case.event, settings, ledger)] for e, case in selected_cases().items()}
