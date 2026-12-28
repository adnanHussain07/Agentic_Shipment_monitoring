"""Prove that a waiting run survives the death of its process and leaves no server behind."""

import argparse
import importlib
import os
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, Final

import psutil
from pydantic import SecretStr
from shipdesk_core.fixtures import load_events
from shipdesk_core.paths import repo_root
from shipdesk_core.settings import Settings

from scripts.testdb import test_database_url

if TYPE_CHECKING:
    from app.graph.checkpointer import Persistence
    from app.graph.runner import RunView, TriageRunner

EVENT_ID: Final = "EV-0007"
APPROVER: Final = "restart-proof"
SERVER: Final = "app.mcp_server.main"
SERVER_EXIT_SECONDS: Final = 10.0


def _settings(database_url: str) -> Settings:
    # note: always postgres and always mock, whatever .env says
    return Settings(
        llm_mode="mock",
        llm_provider="anthropic",
        checkpointer_backend="postgres",
        mcp_transport="stdio",
        database_url=SecretStr(database_url),
        max_runs_per_shipment_per_hour=1000,
    )


def _environment(database_url: str) -> dict[str, str]:
    return os.environ | {
        "LLM_MODE": "mock",
        "LLM_PROVIDER": "anthropic",
        "CHECKPOINTER_BACKEND": "postgres",
        "MCP_TRANSPORT": "stdio",
        "TRACE_EXPORT": "none",
        "DATABASE_URL": database_url,
        # note: a proof can run more than 5 times an hour
        "MAX_RUNS_PER_SHIPMENT_PER_HOUR": "1000",
    }


def child_start(thread_id: str) -> None:
    """Runs until the approval and then hangs with everything open, like a busy worker."""
    settings = Settings()
    with _runner(settings) as (runner, _):
        view = runner.start(load_events()[EVENT_ID], thread_id)
        print(f"{os.getpid()} {view.status}", flush=True)
        time.sleep(600)
    print("clean exit", flush=True)


@contextmanager
def _runner(settings: Settings) -> "Iterator[tuple[TriageRunner, Persistence]]":
    # note: slow to load, so not at the top. the parent does it while the child starts
    from shipdesk_core.llm import get_client

    from app.graph.checkpointer import open_persistence
    from app.graph.runner import TriageRunner
    from app.tools.mcp_client import open_tools

    with (
        open_persistence(settings) as persistence,
        open_tools(settings, persistence.store) as tools,
    ):
        yield TriageRunner(get_client(settings), persistence, settings, tools), persistence


def _is_server(process: psutil.Process) -> bool:
    try:
        return SERVER in process.cmdline()
    except psutil.Error:
        return False


def mcp_servers() -> set[psutil.Process]:
    return {p for p in psutil.process_iter() if _is_server(p)}


def wait_until_gone(processes: set[psutil.Process]) -> list[psutil.Process]:
    _, alive = psutil.wait_procs(processes, timeout=SERVER_EXIT_SECONDS)
    return list(alive)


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
        importlib.import_module("app.graph.runner")
        assert_that(child.stdout is not None, "the child has no output")
        line = child.stdout.readline().split() if child.stdout else []
        assert_that(line[1:] == ["awaiting_approval"], f"the child did not pause: {line}")
        pid = int(line[0])
        servers = {p for p in psutil.Process(pid).children(recursive=True) if _is_server(p)}
        assert_that(bool(servers), "the tools did not run over MCP")
        # note: on windows SIGTERM means TerminateProcess, so no cleanup code runs there either.
        # a venv python on windows is only a launcher, so kill the pid the child reported
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        rest, _ = child.communicate(timeout=30)
        assert_that(child.returncode != 0, "the child was not killed")
        assert_that("clean exit" not in rest, "the child ran its cleanup")
        left = wait_until_gone(servers)
        assert_that(not left, f"the kill left MCP servers: {[p.pid for p in left]}")
        return pid
    finally:
        if child.poll() is None:
            child.kill()


def assert_that(condition: bool, problem: str) -> None:
    if not condition:
        raise AssertionError(problem)


def _view(settings: Settings, thread_id: str) -> "tuple[RunView, list[str]]":
    with _runner(settings) as (runner, persistence):
        return runner.view(thread_id), [i.kind for i in persistence.store.outbox(thread_id)]


def prove() -> None:
    database_url = test_database_url()
    settings, env = _settings(database_url), _environment(database_url)
    thread_id = f"restart-{uuid.uuid4().hex}"
    # note: the developer may have a server of their own running
    servers_before = mcp_servers()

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

    from app.graph.runner import RunRefused

    with _runner(settings) as (runner, _):
        try:
            runner.resume(thread_id, "rejected", APPROVER)
        except RunRefused:
            print("a second decision was refused")
        else:
            raise AssertionError("a second decision was accepted")

    left = wait_until_gone(mcp_servers() - servers_before)
    assert_that(not left, f"MCP servers still running: {[p.pid for p in left]}")
    print("no MCP server process was left behind")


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
