import json
import os
from pathlib import Path

import pytest
from shipdesk_core.fixtures import load_events
from shipdesk_core.metering import Purpose

from weeks.week1.sdk_agent.triage_agent import ALLOWED_TOOLS, run_agent


@pytest.mark.live
async def test_live_session_uses_only_the_two_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_MODE", "live")
    path = tmp_path / "sdk.jsonl"
    # note: set LIVE_REASON to why this run is needed, it goes into the log
    purpose = Purpose(
        run_name="agent sdk live test", run_reason=os.environ["LIVE_REASON"], case="EV-0001"
    )
    answer = await run_agent(load_events()["EV-0001"], log_path=path, purpose=purpose)
    assert isinstance(answer, str)
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    calls = [r for r in rows if r["kind"] == "tool_call"]
    assert calls
    assert {r["tool"] for r in calls} <= ALLOWED_TOOLS
