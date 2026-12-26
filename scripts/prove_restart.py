"""Prove that a run waiting for approval survives the death of its process."""

import argparse
import os
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Sequence
from typing import Final

from pydantic import SecretStr
from shipdesk_core.fixtures import load_events
from shipdesk_core.llm import get_client
from shipdesk_core.paths import repo_root
from shipdesk_core.settings import Settings

from app.graph.checkpointer import open_persistence
from app.graph.runner import RunRefused, RunView, TriageRunner
from scripts.testdb import test_database_url

EVENT_ID: Final = "EV-0007"
APPROVER: Final = "restart-proof"


def _settings(database_url: str) -> Settings:
    # note: always postgres and always mock, whatever .env says
    return Settings(
        llm_mode="mock",
        llm_provider="anthropic",
        checkpointer_backend="postgres",
        database_url=SecretStr(database_url),
    )


def _environment(database_url: str) -> dict[str, str]:
    return os.environ | {
        "LLM_MODE": "mock",
        "LLM_PROVIDER": "anthropic",
        "CHECKPOINTER_BACKEND": "postgres",
        "DATABASE_URL": database_url,
    }


def child_start(thread_id: str) -> None:
    """Runs until the approval and then hangs with everything open, like a busy worker."""
    settings = Settings()
    with open_persistence(settings) as persistence:
        runner = TriageRunner(get_client(settings), persistence, settings)
        view = runner.start(load_events()[EVENT_ID], thread_id)
        print(f"{os.getpid()} {view.status}", flush=True)
        time.sleep(600)
    print("clean exit", flush=True)


def _command(*args: str) -> list[str]:
    return [sys.executable, "-m", *args]


def kill_while_waiting(thread_id: str, env: dict[str, str]) -> int:
    child = subprocess.Popen(  # noqa: S603
        _command("scripts.prove_restart", "--child", thread_id),
        cwd=repo_root(),
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert_that(child.stdout is not None, "the child has no output")
        line = child.stdout.readline().split() if child.stdout else []
        assert_that(line[1:] == ["awaiting_approval"], f"the child did not pause: {line}")
        pid = int(line[0])
        # note: on windows SIGTERM means TerminateProcess, so no cleanup code runs there either.
        # a venv python on windows is only a launcher, so kill the pid the child reported
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        rest, _ = child.communicate(timeout=30)
        assert_that(child.returncode != 0, "the child was not killed")
        assert_that("clean exit" not in rest, "the child ran its cleanup")
        return pid
    finally:
        if child.poll() is None:
            child.kill()


def assert_that(condition: bool, problem: str) -> None:
    if not condition:
        raise AssertionError(problem)


def _view(settings: Settings, thread_id: str) -> tuple[RunView, list[str]]:
    with open_persistence(settings) as persistence:
        runner = TriageRunner(get_client(settings), persistence, settings)
        return runner.view(thread_id), [i.kind for i in persistence.store.outbox(thread_id)]


def prove() -> None:
    database_url = test_database_url()
    settings, env = _settings(database_url), _environment(database_url)
    thread_id = f"restart-{uuid.uuid4().hex}"

    pid = kill_while_waiting(thread_id, env)
    print(f"process {pid} paused at the approval and was killed")

    before, outbox = _view(settings, thread_id)
    assert_that(before.status == "awaiting_approval", f"status after the kill: {before.status}")
    assert_that(before.decision is None and not outbox, "something ran before the approval")
    print("the checkpoint in Postgres still waits for a decision")

    decide = ["--thread", thread_id, "--decision", "approved", "--by", APPROVER]
    resumed = subprocess.run(  # noqa: S603
        _command("app.cli", "resume", *decide),
        cwd=repo_root(),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert_that(resumed.returncode == 0, f"resume failed: {resumed.stderr}")
    print("a new process resumed the same thread")

    after, outbox = _view(settings, thread_id)
    assert_that(after.status == "finished", f"status after resume: {after.status}")
    assert_that(
        after.decision is not None
        and (after.decision.decision, after.decision.by) == ("approved", APPROVER),
        f"the human decision is not in the final state: {after.decision}",
    )
    assert_that(after.usage == before.usage, "the specialist ran again")
    assert_that(outbox == ["reroute_stub"], f"unexpected outbox: {outbox}")
    print("the decision is in the final state, the specialist did not run twice")

    with open_persistence(settings) as persistence:
        try:
            TriageRunner(get_client(settings), persistence, settings).resume(
                thread_id, "rejected", APPROVER
            )
        except RunRefused:
            print("a second decision was refused")
        else:
            raise AssertionError("a second decision was accepted")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Kill a paused run and resume it elsewhere.")
    parser.add_argument("--child", metavar="THREAD", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.child:
        child_start(args.child)
        return 0
    try:
        prove()
    except AssertionError as exc:
        print(f"FAIL: {exc}")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
