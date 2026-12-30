"""Guards around the graph, because LangGraph itself accepts a resume on any thread."""

import datetime as dt
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from threading import BoundedSemaphore
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command, StateSnapshot
from langsmith import tracing_context
from pydantic import ValidationError
from shipdesk_core.schemas import CarrierId, Contract, ExceptionEvent, TriageResult
from shipdesk_core.settings import Settings
from shipdesk_core.specialists import SPECIALISTS, Specialist

from app.graph.build_graph import build_graph
from app.graph.carrier_agents import ModelClient, ModelTurn
from app.graph.checkpointer import Persistence
from app.graph.state import (
    ApprovalRequest,
    CarrierFinding,
    Execution,
    HumanDecision,
    ModelUsage,
    TriageState,
)
from app.security.limits import over_run_limit
from app.tools.gateway import ToolGateway
from observability.instrumentation import run_span

APPROVAL_NODE = "human_approval"


class Progress(Contract):
    """What a run is doing, for a person who watches. Only the final result counts."""

    step: str
    turn: ModelTurn | None = None


Report = Callable[[Progress], None]


class RunRefused(ValueError):
    """The request doesn't fit the state the run is in."""


class RunView(Contract):
    """A run as the caller sees it, read back from the checkpoint."""

    thread_id: str
    event_id: str
    status: Literal["awaiting_approval", "unfinished", "finished"]
    trace_id: str
    tainted: bool
    approval: ApprovalRequest | None
    result: TriageResult | None
    findings: list[CarrierFinding]
    # note: what the carrier wrote, word for word and untrusted. empty if our check stopped a note
    carrier_notes: list[str]
    decision: HumanDecision | None
    execution: Execution | None
    usage: list[ModelUsage]


def _carrier_notes(event: ExceptionEvent, findings: list[CarrierFinding]) -> list[str]:
    if any(f.review_reason == "injection_detected" for f in findings):
        return []
    notes = [event.raw_payload.notes or "", *(n for f in findings for n in f.scan_notes)]
    return list(dict.fromkeys(n for n in notes if n.strip()))


class TriageRunner:
    def __init__(
        self,
        client: ModelClient,
        persistence: Persistence,
        settings: Settings,
        tools: ToolGateway,
        specialists: Mapping[CarrierId, Specialist] = SPECIALISTS,
        slots: BoundedSemaphore | None = None,
    ) -> None:
        self._store = persistence.store
        self._settings = settings
        self._graph = build_graph(client, persistence, settings, tools, specialists)
        # note: the api makes a runner per run, they share these
        self._slots = slots or BoundedSemaphore(settings.max_parallel_runs)

    @contextmanager
    def _exclusive(self, thread_id: str) -> Iterator[None]:
        # note: slot first, so a run that waits for its turn holds no connection
        with self._slots, self._store.thread_lock(thread_id):
            yield

    @staticmethod
    def _config(thread_id: str) -> RunnableConfig:
        return {"configurable": {"thread_id": thread_id}}

    def _snapshot(self, thread_id: str) -> StateSnapshot:
        return self._graph.get_state(self._config(thread_id))

    def _existing(self, thread_id: str) -> StateSnapshot:
        snapshot = self._snapshot(thread_id)
        if not snapshot.values:
            raise RunRefused(f"no run with thread {thread_id}")
        return snapshot

    def _invoke(
        self,
        thread_id: str,
        step: TriageState | Command[Any] | None,
        report: Report | None = None,
    ) -> RunView:
        # note: a LANGSMITH_TRACING left in the environment would upload shipment data
        with tracing_context(enabled=False):
            # note: sync saves each step before the next one starts, so a kill loses nothing
            for mode, chunk in self._graph.stream(
                step,
                self._config(thread_id),
                durability="sync",
                stream_mode=["updates", "custom"],
            ):
                if report is None:
                    continue
                if isinstance(chunk, ModelTurn):
                    report(Progress(step="model", turn=chunk))
                elif mode == "updates" and isinstance(chunk, dict):
                    # note: the interrupt comes as an update too, the final view shows it
                    for node in chunk.keys() - {"__interrupt__"}:
                        report(Progress(step=node))
        return self.view(thread_id)

    def start(
        self, event: ExceptionEvent, thread_id: str | None = None, report: Report | None = None
    ) -> RunView:
        thread_id = thread_id or uuid.uuid4().hex
        with self._exclusive(thread_id):
            # note: a used thread would keep its old findings and its old approval
            if self._snapshot(thread_id).values:
                raise RunRefused(f"thread {thread_id} already exists, start a new one")
            over_limit = over_run_limit(self._store, event, thread_id, self._settings)
            with run_span("start", thread_id, event, self._settings) as run:
                trace_id, root_span_id = run.ids or (uuid.uuid4().hex, None)
                view = self._invoke(
                    thread_id,
                    {
                        "event": event,
                        "thread_id": thread_id,
                        "trace_id": trace_id,
                        "root_span_id": root_span_id,
                        "tainted": False,
                        "over_run_limit": over_limit,
                        "triage_result": None,
                        "human_decision": None,
                        "execution": None,
                    },
                    report,
                )
                run.finish(view.status, view.result, view.tainted)
                return view

    def _go_on(
        self,
        step: Literal["resume", "continue"],
        thread_id: str,
        state: Mapping[str, Any],
        command: Command[Any] | None,
    ) -> RunView:
        with run_span(
            step,
            thread_id,
            state["event"],
            self._settings,
            trace_id=state["trace_id"],
            root_span_id=state.get("root_span_id"),
        ) as run:
            view = self._invoke(thread_id, command)
            run.finish(view.status, view.result, view.tainted)
            return view

    def resume(self, thread_id: str, decision: str, by: str) -> RunView:
        try:
            answer = HumanDecision.model_validate(
                {"decision": decision, "by": by, "decided_at": dt.datetime.now(dt.UTC)}
            )
        except ValidationError as exc:
            raise RunRefused(
                "a decision must be approved or rejected, with the name of who decided"
            ) from exc
        # note: check inside the lock, or two people could both see an open request
        with self._exclusive(thread_id):
            snapshot = self._existing(thread_id)
            if snapshot.next != (APPROVAL_NODE,) or not snapshot.interrupts:
                raise RunRefused(f"thread {thread_id} is not waiting for a decision")
            command: Command[Any] = Command(resume=answer.model_dump(mode="json"))
            return self._go_on("resume", thread_id, snapshot.values, command)

    def carry_on(self, thread_id: str) -> RunView:
        """Finish a run that a crash or an API error stopped. Never answers an approval."""
        with self._exclusive(thread_id):
            snapshot = self._existing(thread_id)
            if snapshot.interrupts:
                raise RunRefused(f"thread {thread_id} is waiting for a decision")
            if not snapshot.next:
                raise RunRefused(f"thread {thread_id} is already finished")
            return self._go_on("continue", thread_id, snapshot.values, None)

    def view(self, thread_id: str) -> RunView:
        snapshot = self._existing(thread_id)
        state = snapshot.values
        waiting = next(iter(snapshot.interrupts), None)
        findings = state.get("carrier_findings", [])
        return RunView(
            thread_id=thread_id,
            event_id=state["event"].event_id,
            status="awaiting_approval"
            if waiting
            else "unfinished"
            if snapshot.next
            else "finished",
            trace_id=state["trace_id"],
            tainted=state["tainted"],
            approval=ApprovalRequest.model_validate(waiting.value) if waiting else None,
            result=state.get("triage_result"),
            findings=findings,
            carrier_notes=_carrier_notes(state["event"], findings),
            decision=state.get("human_decision"),
            execution=state.get("execution"),
            usage=state.get("usage", []),
        )
