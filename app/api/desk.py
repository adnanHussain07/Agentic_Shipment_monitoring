"""Starts, answers and lists runs for the API and for the worker that takes in new events."""

import logging
import threading
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

import psycopg
from shipdesk_core.llm import get_client
from shipdesk_core.metering import (
    MOCK_REASON,
    Purpose,
    live_meter,
    open_live_ledger,
)
from shipdesk_core.schemas import Contract, ExceptionEvent, IngestReceipt, ToolError
from shipdesk_core.settings import Settings

from app.caching import prewarm, prewarm_purpose
from app.graph.carrier_agents import ModelClient
from app.graph.checkpointer import Persistence
from app.graph.executor import ActionUnavailable
from app.graph.runner import Report, RunRefused, RunView, TriageRunner
from app.routing import is_outage
from app.storage import CaseStore, ClosedSummary, PendingCase, ThreadBusy
from app.tools.actions import ingest_event
from app.tools.gateway import ToolGateway

logger = logging.getLogger(__name__)

MAX_TRIES: Final = 3
LIST_LIMIT: Final = 50


class Cases(Contract):
    not_triaged: list[PendingCase]
    open: list[RunView]
    closed: list[ClosedSummary]


class Desk:
    def __init__(self, settings: Settings, persistence: Persistence, tools: ToolGateway) -> None:
        self._settings = settings
        self._persistence = persistence
        self._tools = tools
        self._slots = threading.BoundedSemaphore(settings.max_parallel_runs)
        live = settings.llm_mode == "live"
        self._reason = settings.live_reason if live else MOCK_REASON
        # note: one for all runs, or runs side by side could go over the limit together
        self._ledger = open_live_ledger() if live else None
        # note: fails here without a reason, not at the first request
        self._purpose("start")

    @property
    def store(self) -> CaseStore:
        return self._persistence.store

    def _purpose(self, case: str) -> Purpose:
        return Purpose(run_name="api", run_reason=self._reason, case=case)

    def _client(self, purpose: Purpose) -> ModelClient:
        meter = live_meter(self._settings, purpose, run_id=uuid.uuid4().hex, ledger=self._ledger)
        return get_client(self._settings, meter)

    def _runner(self, case: str) -> TriageRunner:
        # note: one per run, so the log of live requests knows which case each one was for
        return TriageRunner(
            self._client(self._purpose(case)),
            self._persistence,
            self._settings,
            self._tools,
            slots=self._slots,
        )

    def prewarm(self) -> None:
        prewarm(self._client(prewarm_purpose(self._reason)), self._settings)

    def ingest(self, event: ExceptionEvent) -> IngestReceipt | ToolError:
        return ingest_event(self.store, event)

    def start(self, event: ExceptionEvent, thread_id: str, report: Report | None = None) -> RunView:
        return self._runner(event.event_id).start(event, thread_id, report)

    def resume(self, thread_id: str, decision: str, by: str) -> RunView:
        return self._runner(f"thread {thread_id}").resume(thread_id, decision, by)

    def carry_on(self, thread_id: str) -> RunView:
        return self._runner(f"thread {thread_id}").carry_on(thread_id)

    def view(self, thread_id: str) -> RunView | None:
        try:
            return self._runner(f"thread {thread_id}").view(thread_id)
        except RunRefused:
            return None

    def cases(self) -> Cases:
        opened = [self.view(thread) for thread in self.store.open_runs(LIST_LIMIT)]
        return Cases(
            not_triaged=self.store.not_triaged(LIST_LIMIT),
            open=[view for view in opened if view],
            closed=self.store.closed_cases(LIST_LIMIT),
        )

    def triage_pending(self, event: ExceptionEvent) -> None:
        """The thread ID comes from the event, so a second worker or a restart can't repeat it."""
        thread_id = f"event-{event.event_id}"
        try:
            view = self.view(thread_id)
            if view is None:
                self.start(event, thread_id)
            elif view.status == "unfinished":
                self.carry_on(thread_id)
        except ThreadBusy:
            # note: another worker has it
            return
        self.store.set_pending(event.event_id, "done")


def _will_pass(exc: Exception) -> bool:
    """Something is down. The event is fine, so it waits and doesn't use up its tries."""
    return isinstance(exc, ActionUnavailable) or is_outage(exc)


class PendingWorker:
    """Takes in the events that came over MCP or /ingest, oldest first."""

    def __init__(self, desk: Desk, seconds: float) -> None:
        self._desk = desk
        self._seconds = seconds
        self._stop = threading.Event()
        # note: starts again after a restart. three more tries do no harm
        self._failures: Counter[str] = Counter()
        self._thread = threading.Thread(target=self._loop, name="pending-cases", daemon=True)

    def run_once(self) -> None:
        for event in self._desk.store.waiting(LIST_LIMIT):
            if self._stop.is_set():
                return
            event_id = event.event_id
            try:
                self._desk.triage_pending(event)
            except psycopg.Error:
                raise
            except Exception as exc:
                # note: any error, or one bad event would stop all the ones behind it
                logger.warning("triage of %s failed: %s", event_id, type(exc).__name__)
                if _will_pass(exc):
                    continue
                self._failures[event_id] += 1
                if self._failures[event_id] >= MAX_TRIES:
                    self._desk.store.set_pending(event_id, "failed")

    def _loop(self) -> None:
        while not self._stop.wait(self._seconds):
            try:
                self.run_once()
            except psycopg.Error as exc:
                logger.warning("pending cases can't be read: %s", type(exc).__name__)
            except Exception:
                # note: one bad case must not stop all the others for good
                logger.exception("the worker for pending cases had an error")

    @contextmanager
    def running(self) -> Iterator[None]:
        self._thread.start()
        try:
            yield
        finally:
            self._stop.set()
            # note: a run that is cut off here is continued after the next start
            self._thread.join(timeout=10)
