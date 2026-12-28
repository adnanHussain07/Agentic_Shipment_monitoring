"""The deterministic version: code routes, and the approval waits in SQLite."""

import json
from pathlib import Path
from typing import Any, Literal

import quiet  # noqa: F401
from crewai.flow.async_feedback import HumanFeedbackPending, PendingFeedbackContext
from crewai.flow.flow import Flow, listen, or_, router, start
from crewai.flow.human_feedback import HumanFeedbackResult, human_feedback
from crewai.flow.persistence import persist
from crewai.flow.persistence.sqlite import SQLiteFlowPersistence
from pydantic import BaseModel, Field
from shipdesk_core.answers import LookupCall, ReviewReason
from shipdesk_core.paths import repo_root
from shipdesk_core.policy import EXECUTABLE, approval_required
from shipdesk_core.schemas import CarrierId, ExceptionEvent, TriageResult
from shipdesk_core.specialists import event_prompt
from specialist import Case, LLMFactory, make_specialist

FLOW_DB = repo_root() / "data" / "crewai" / "flow.db"


class Decision(BaseModel):
    decision: Literal["approved", "rejected"]
    by: str = Field(min_length=1, pattern=r"\S")


class FlowState(BaseModel):
    id: str = ""
    event: ExceptionEvent | None = None
    lookups: list[LookupCall] = Field(default_factory=list)
    tainted: bool = False
    result: TriageResult | None = None
    review_reason: ReviewReason | None = None
    decision: Decision | None = None
    executed: str | None = None


class PauseForPerson:
    """Stops the Flow instead of reading an answer from the console."""

    def request_feedback(self, context: PendingFeedbackContext, flow: Flow[Any]) -> str:
        raise HumanFeedbackPending(context=context)


@persist()
class TriageFlow(Flow[FlowState]):
    make_llm: Any = Field(default=None, exclude=True)
    actions_log: Path = Field(default=FLOW_DB.with_name("flow_actions.jsonl"), exclude=True)

    @start()
    def receive_event(self) -> str:
        if self.state.event is None:
            raise ValueError("the flow needs an event")
        return self.state.event.event_id

    @router(receive_event)
    def route_by_carrier(self) -> CarrierId:
        assert self.state.event  # noqa: S101
        return self.state.event.carrier

    @listen("dhl")
    def run_dhl(self) -> None:
        self._triage("dhl")

    @listen("maersk")
    def run_maersk(self) -> None:
        self._triage("maersk")

    @listen("regional_ground")
    def run_regional(self) -> None:
        self._triage("regional_ground")

    @router(or_(run_dhl, run_maersk, run_regional))
    def check_policy(self) -> Literal["ask", "act", "done"]:
        result = self.state.result
        if result is None or result.recommended_action not in EXECUTABLE:
            return "done"
        return "ask" if approval_required(result, tainted=self.state.tainted) else "act"

    @listen("ask")
    @human_feedback(message="Approve this action?", provider=PauseForPerson())
    def ask_person(self) -> dict[str, Any]:
        assert self.state.result  # noqa: S101
        return self.state.result.model_dump(mode="json")

    @router(ask_person)
    def read_decision(self, answer: HumanFeedbackResult) -> Literal["act", "done"]:
        self.state.decision = Decision.model_validate_json(answer.feedback)
        return "act" if self.state.decision.decision == "approved" else "done"

    @listen("act")
    def execute(self) -> None:
        self.record_action()

    def record_action(self) -> None:
        """A stub. It only writes a line, no carrier or customer is contacted."""
        assert self.state.result  # noqa: S101
        action = self.state.result.recommended_action
        line = {
            "thread": self.state.id,
            "action": action,
            "by": self.state.decision.by if self.state.decision else None,
        }
        self.actions_log.parent.mkdir(parents=True, exist_ok=True)
        with self.actions_log.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(line) + "\n")
        self.state.executed = action

    def _triage(self, carrier: CarrierId) -> None:
        assert self.state.event  # noqa: S101
        case = Case.of(self.state.event)
        make_specialist(carrier, case, self.make_llm).kickoff(event_prompt(case.event))
        self.state.result, self.state.review_reason = case.conclude(case.submitted)
        self.state.lookups, self.state.tainted = case.lookups, case.tainted


def _open(db: Path) -> SQLiteFlowPersistence:
    db.parent.mkdir(parents=True, exist_ok=True)
    return SQLiteFlowPersistence(str(db))


def _flow_options(db: Path) -> dict[str, Any]:
    return {
        "suppress_flow_events": True,
        "actions_log": db.with_name(f"{db.stem}_actions.jsonl"),
    }


def is_waiting(thread_id: str, db: Path = FLOW_DB) -> bool:
    return _open(db).load_pending_feedback(thread_id) is not None


def start_flow(
    event: ExceptionEvent, thread_id: str, make: LLMFactory, db: Path = FLOW_DB
) -> FlowState:
    store = _open(db)
    # note: a used id would load the old state, approval included
    if store.load_state(thread_id):
        raise ValueError(f"thread {thread_id} already exists, start a new one")
    flow = TriageFlow(persistence=store, make_llm=make, **_flow_options(db))
    flow.kickoff(inputs={"id": thread_id, "event": event})
    return flow.state


def load_paused(thread_id: str, db: Path = FLOW_DB) -> TriageFlow:
    flow = TriageFlow.from_pending(thread_id, _open(db), **_flow_options(db))
    if not isinstance(flow, TriageFlow):
        raise TypeError("the saved run is not a TriageFlow")
    return flow


def resume_flow(thread_id: str, decision: Decision, db: Path = FLOW_DB) -> FlowState:
    flow = load_paused(thread_id, db)
    flow.resume(decision.model_dump_json())
    return flow.state
