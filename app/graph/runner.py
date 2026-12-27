"""Guards around the graph, because LangGraph itself accepts a resume on any thread."""

import datetime as dt
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from threading import BoundedSemaphore
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command, StateSnapshot
from langsmith import tracing_context
from pydantic import ValidationError
from shipdesk_core.schemas import Contract, ExceptionEvent, TriageResult
from shipdesk_core.settings import Settings

from app.graph.build_graph import build_graph
from app.graph.carrier_agents import ModelClient
from app.graph.checkpointer import Persistence
from app.graph.state import (
    ApprovalRequest,
    CarrierFinding,
    Execution,
    HumanDecision,
    ModelUsage,
    TriageState,
)
from app.tools.gateway import ToolGateway

APPROVAL_NODE = "human_approval"


class RunRefused(ValueError):
    """The request doesn't fit the state the run is in."""


class RunView(Contract):
    """A run as the caller sees it, read back from the checkpoint."""

    thread_id: str
    status: Literal["awaiting_approval", "unfinished", "finished"]
    trace_id: str
    tainted: bool
    approval: ApprovalRequest | None
    result: TriageResult | None
    findings: list[CarrierFinding]
    decision: HumanDecision | None
    execution: Execution | None
    usage: list[ModelUsage]


class TriageRunner:
    def __init__(
        self,
        client: ModelClient,
        persistence: Persistence,
        settings: Settings,
        tools: ToolGateway,
    ) -> None:
        self._store = persistence.store
        self._graph = build_graph(client, persistence, settings, tools)
        self._slots = BoundedSemaphore(settings.max_parallel_runs)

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

    def _invoke(self, thread_id: str, step: TriageState | Command[Any] | None) -> RunView:
        # note: a LANGSMITH_TRACING left in the environment would upload shipment data
        with tracing_context(enabled=False):
            # note: sync saves each step before the next one starts, so a kill loses nothing
            self._graph.invoke(step, self._config(thread_id), durability="sync")
        return self.view(thread_id)

    def start(self, event: ExceptionEvent, thread_id: str | None = None) -> RunView:
        thread_id = thread_id or uuid.uuid4().hex
        with self._exclusive(thread_id):
            # note: a used thread would keep its old findings and its old approval
            if self._snapshot(thread_id).values:
                raise RunRefused(f"thread {thread_id} already exists, start a new one")
            return self._invoke(
                thread_id,
                {
                    "event": event,
                    "thread_id": thread_id,
                    "trace_id": uuid.uuid4().hex,
                    "tainted": False,
                    "triage_result": None,
                    "human_decision": None,
                    "execution": None,
                },
            )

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
            return self._invoke(thread_id, Command(resume=answer.model_dump(mode="json")))

    def carry_on(self, thread_id: str) -> RunView:
        """Finish a run that a crash or an API error stopped. Never answers an approval."""
        with self._exclusive(thread_id):
            snapshot = self._existing(thread_id)
            if snapshot.interrupts:
                raise RunRefused(f"thread {thread_id} is waiting for a decision")
            if not snapshot.next:
                raise RunRefused(f"thread {thread_id} is already finished")
            return self._invoke(thread_id, None)

    def view(self, thread_id: str) -> RunView:
        snapshot = self._existing(thread_id)
        state = snapshot.values
        waiting = next(iter(snapshot.interrupts), None)
        return RunView(
            thread_id=thread_id,
            status="awaiting_approval"
            if waiting
            else "unfinished"
            if snapshot.next
            else "finished",
            trace_id=state["trace_id"],
            tainted=state["tainted"],
            approval=ApprovalRequest.model_validate(waiting.value) if waiting else None,
            result=state.get("triage_result"),
            findings=state.get("carrier_findings", []),
            decision=state.get("human_decision"),
            execution=state.get("execution"),
            usage=state.get("usage", []),
        )
