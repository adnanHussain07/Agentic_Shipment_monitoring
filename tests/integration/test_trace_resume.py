"""A paused run is resumed by another process, and both write one trace."""

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from shipdesk_core.paths import repo_root

from observability import show_trace
from scripts.testdb import test_database_url as database_url

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_two_processes_one_trace(decision: str, tmp_path: Path) -> None:
    thread, path = f"trace-{uuid.uuid4().hex}", tmp_path / "traces.jsonl"
    env = os.environ | {
        "CHECKPOINTER_BACKEND": "postgres",
        "DATABASE_URL": database_url(),
        "TRACE_JSONL_PATH": str(path),
    }

    def cli(*args: str) -> str:
        done = subprocess.run(
            [sys.executable, "-m", "app.cli", *args, "--thread", thread],
            cwd=repo_root(),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=90,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        return next(
            line.split()[1] for line in done.stdout.splitlines() if line.startswith("trace_id:")
        )

    first = cli("run", "--shipment", "SH-0007")
    before = show_trace.read_spans(path)
    assert not any(s["name"] == "executor" for s in before)
    second = cli("resume", "--decision", decision, "--by", "Sam")
    after = show_trace.read_spans(path)[len(before) :]

    assert first == second
    assert {show_trace.trace_id(s) for s in before + after} == {first}
    root = next(s for s in before if s["name"] == "invoke_workflow shipment-triage")
    resumed = next(s for s in after if s["name"] == "resume shipment-triage")
    assert resumed["parent_id"] == root["context"]["span_id"]
    children = [s for s in after if s["parent_id"] == resumed["context"]["span_id"]]
    expected = ["human_approval", "executor"] if decision == "approved" else ["human_approval"]
    assert [s["name"] for s in children] == expected
    assert children[0]["attributes"]["shipdesk.approval.status"] == decision
