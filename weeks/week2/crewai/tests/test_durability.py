"""What survives a kill, and what doesn't. The weakness tests document gaps we did not close."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import Desk
from crew_version.crew import build_crew
from crewai.state.checkpoint_config import CheckpointConfig
from flow_version.triage_flow import (
    Decision,
    is_waiting,
    load_paused,
    resume_flow,
    start_flow,
)
from shipdesk_core.fixtures import load_events
from shipdesk_core.metering import BudgetExceeded, Ledger
from specialist import Case

CHILD = Path(__file__).with_name("child.py")
REROUTE = load_events()["EV-0007"]
HOLIDAY = load_events()["EV-0002"]
SAM, KIM = Decision(decision="approved", by="Sam"), Decision(decision="approved", by="Kim")


def command(mode: str, db: Path) -> list[str]:
    return [sys.executable, str(CHILD), mode, str(db)]


def child(mode: str, db: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ | {"PYTHONUTF8": "1"}
    return subprocess.run(
        command(mode, db), capture_output=True, encoding="utf-8", timeout=60, env=env, check=False
    )


def actions(db: Path) -> list[str]:
    log = db.with_name("flow_actions.jsonl")
    return [json.loads(line)["by"] for line in log.read_text().splitlines()] if log.exists() else []


def test_a_paused_flow_survives_a_kill(tmp_path: Path) -> None:
    db = tmp_path / "flow.db"
    env = os.environ | {"PYTHONUTF8": "1"}
    with subprocess.Popen(
        command("start", db), stdout=subprocess.PIPE, encoding="utf-8", env=env
    ) as process:
        assert process.stdout
        assert any("PAUSED" in line for line in process.stdout)
        process.kill()
    assert is_waiting("t1", db)
    assert actions(db) == []
    done = child("resume", db)
    assert "EXECUTED recommend_reroute" in done.stdout, done.stderr[-2000:]
    assert actions(db) == ["Sam"]
    with pytest.raises(ValueError, match="No pending feedback"):
        resume_flow("t1", KIM, db)


def test_a_rejected_reroute_does_nothing(desk: Desk) -> None:
    start_flow(REROUTE, "t1", desk.make, desk.db)
    state = resume_flow("t1", Decision(decision="rejected", by="Sam"), desk.db)
    assert state.executed is None
    assert actions(desk.db) == []


def test_a_used_thread_is_refused(desk: Desk) -> None:
    start_flow(REROUTE, "t1", desk.make, desk.db)
    with pytest.raises(ValueError, match="already exists"):
        start_flow(REROUTE, "t1", desk.make, desk.db)


def test_weakness_a_crash_after_the_approval_loses_the_action(desk: Desk) -> None:
    start_flow(REROUTE, "t1", desk.make, desk.db)
    assert child("crash", desk.db).returncode == 9
    assert actions(desk.db) == []
    # note: the approval is used up, so nobody can resume this run
    with pytest.raises(ValueError, match="No pending feedback"):
        resume_flow("t1", SAM, desk.db)
    # note: the only trace left is the saved state, approved but not executed
    saved = json.loads(json.dumps(load_state(desk.db)))
    assert saved["decision"]["by"] == "Sam"
    assert saved["executed"] is None


def test_weakness_two_people_can_both_approve(desk: Desk) -> None:
    start_flow(REROUTE, "t1", desk.make, desk.db)
    first, second = load_paused("t1", desk.db), load_paused("t1", desk.db)
    first.resume(SAM.model_dump_json())
    second.resume(KIM.model_dump_json())
    assert actions(desk.db) == ["Sam", "Kim"]


def load_state(db: Path) -> object:
    from crewai.flow.persistence.sqlite import SQLiteFlowPersistence

    return SQLiteFlowPersistence(str(db)).load_state("t1")


@pytest.mark.parametrize(("limit", "saved"), [(4, False), (100, True)])
def test_weakness_a_crew_only_saves_after_the_whole_task(
    desk: Desk, limit: int, saved: bool
) -> None:
    desk.ledger = Ledger(desk.db.with_name("calls.jsonl"), max_requests=limit, max_usd=1.0)
    folder = desk.db.with_name("checkpoints")
    crew = build_crew(Case.of(HOLIDAY), desk.make, CheckpointConfig(location=str(folder)))
    if saved:
        crew.kickoff()
    else:
        # note: the specialist is done here, only the manager's last reply is missing
        with pytest.raises(BudgetExceeded):
            crew.kickoff()
    assert any(folder.rglob("*.json")) is saved
