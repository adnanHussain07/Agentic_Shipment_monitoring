"""The same graph on a real Postgres, in a database of its own."""

import subprocess
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg
import pytest
from pydantic import SecretStr
from shipdesk_core.paths import repo_root
from shipdesk_core.settings import Settings

from app.graph.checkpointer import POOL_SIZE, open_persistence
from app.graph.runner import RunRefused
from app.storage import ThreadBusy
from scripts.testdb import test_database_url as database_url
from tests.graph_helpers import EVENTS, RecordingMessages, open_runner

pytestmark = pytest.mark.integration


@pytest.fixture
def settings() -> Iterator[Settings]:
    url = database_url()
    settings = Settings(checkpointer_backend="postgres", database_url=SecretStr(url))
    with open_persistence(settings):
        pass
    with psycopg.connect(url, autocommit=True) as conn:
        assert conn.info.dbname.endswith("_test")
        # note: older verdicts would show up as memory in the next test
        conn.execute("TRUNCATE cases, outbox, pending_cases, runs")
    yield settings


def test_a_paused_run_is_resumed_over_a_new_connection(settings: Settings) -> None:
    with open_runner(settings=settings) as (runner, _):
        paused = runner.start(EVENTS["EV-0007"])
    with open_runner(settings=settings) as (runner, persistence):
        assert runner.view(paused.thread_id) == paused
        done = runner.resume(paused.thread_id, "approved", "Sam")
        assert [i.kind for i in persistence.store.outbox(paused.thread_id)] == ["reroute_stub"]
        with pytest.raises(RunRefused):
            runner.resume(paused.thread_id, "rejected", "Kim")
    assert done.usage == paused.usage
    assert done.decision and done.decision.by == "Sam"


def test_a_rejected_reroute_leaves_the_outbox_empty(settings: Settings) -> None:
    with open_runner(settings=settings) as (runner, persistence):
        paused = runner.start(EVENTS["EV-0007"])
        runner.resume(paused.thread_id, "rejected", "Sam")
        assert persistence.store.outbox(paused.thread_id) == []


def test_memory_works_on_postgres(settings: Settings) -> None:
    event = EVENTS["EV-0007"]
    later = event.model_copy(
        update={"event_id": "EV-8001", "occurred_at": event.occurred_at.replace(year=2027)}
    )
    with open_runner(settings=settings) as (runner, persistence):
        runner.resume(runner.start(event).thread_id, "rejected", "Sam")
        [prior] = persistence.store.prior_verdicts(later, 5)
        assert persistence.store.prior_verdicts(event, 5) == []
    assert prior.human_decision == "rejected"
    assert prior.occurred_at == event.occurred_at


def test_the_lock_holds_between_connections(settings: Settings) -> None:
    with open_persistence(settings) as one, open_persistence(settings) as two:
        with one.store.thread_lock("t1"):
            with pytest.raises(ThreadBusy), two.store.thread_lock("t1"):
                pass
            with two.store.thread_lock("t2"):
                pass
        with two.store.thread_lock("t1"):
            pass


def test_only_one_of_two_people_can_decide(settings: Settings) -> None:
    with (
        open_runner(settings=settings) as (one, persistence),
        open_runner(settings=settings) as (
            two,
            _,
        ),
    ):
        thread_id = one.start(EVENTS["EV-0007"]).thread_id

        def decide(runner_and_name: tuple[object, str]) -> str:
            runner, name = runner_and_name
            try:
                runner.resume(thread_id, "approved", name)  # type: ignore[attr-defined]
            except (RunRefused, ThreadBusy):
                return "refused"
            return name

        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(decide, [(one, "Sam"), (two, "Kim")]))
        assert answers.count("refused") == 1
        decision = one.view(thread_id).decision
        assert decision and decision.by in answers
        assert len(persistence.store.outbox(thread_id)) == 1


def test_more_parallel_runs_than_pool_connections(settings: Settings) -> None:
    count = POOL_SIZE + 3
    everyone = threading.Barrier(count)

    class Together(RecordingMessages):
        def create(self, **kwargs: Any) -> Any:
            # note: nobody goes on until every run is in its model call with its lock held
            if len(kwargs["messages"]) == 1:
                everyone.wait(timeout=20)
            return super().create(**kwargs)

    settings = settings.model_copy(update={"max_parallel_runs": count})
    with (
        open_runner(Together(), settings) as (runner, _),
        ThreadPoolExecutor(count) as pool,
    ):
        views = list(pool.map(lambda _: runner.start(EVENTS["EV-0003"]), range(count)))
    assert [v.status for v in views] == ["finished"] * count


def test_a_lost_lock_connection_does_not_fail_the_run(settings: Settings) -> None:
    url = settings.database_url.get_secret_value()
    with (
        open_persistence(settings) as persistence,
        psycopg.connect(url, autocommit=True) as admin,
        persistence.store.thread_lock("t1"),
    ):
        killed = admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_locks WHERE locktype = 'advisory'"
            " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
        ).fetchall()
        assert len(killed) == 1


def test_the_restart_proof_passes() -> None:
    proof = subprocess.run(
        [sys.executable, "scripts/prove_restart.py"],
        cwd=repo_root(),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert proof.returncode == 0, proof.stdout + proof.stderr
    assert proof.stdout.splitlines()[-1] == "PASS"
