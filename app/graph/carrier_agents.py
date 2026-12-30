"""One tool loop for all three specialists. They differ in prompt and tools only."""

import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Final

from anthropic import Anthropic, APIError
from anthropic.types import (
    Message,
    MessageParam,
    TextBlock,
    ToolResultBlockParam,
    ToolUseBlock,
)
from langgraph.config import get_stream_writer
from shipdesk_core.answers import LookupCall, ReviewReason, check_answer, read_answer, review_result
from shipdesk_core.llm import MockAnthropic
from shipdesk_core.policy import (
    apply_injection_gate,
    is_dismissal,
    real_problems,
    refuse_dismissal,
    result_mismatch,
)
from shipdesk_core.providers import require_anthropic
from shipdesk_core.schemas import (
    CarrierId,
    Contract,
    CustomsCheck,
    ExceptionEvent,
    ShipmentHistory,
    ToolError,
    TriageResult,
)
from shipdesk_core.settings import Settings
from shipdesk_core.specialists import SPECIALISTS, Specialist, event_prompt
from shipdesk_core.strict import SUBMIT_TOOL
from shipdesk_core.tools import ToolOutcome
from shipdesk_core.untrusted import check_history, data_block, scan_notes

from app.caching import system_of, tools_of
from app.concurrency import run_parallel, without_repeats
from app.graph.state import (
    CarrierFinding,
    ModelUsage,
    Node,
    PriorVerdict,
    TriageState,
)
from app.graph.supervisor import ROUTES, CarrierNode
from app.memory.store import VerdictSource, as_prompt, recall
from app.routing import Route, escalated, first_route, is_outage
from app.security.limits import CallLimits
from app.security.taint import Taint
from app.tools.gateway import ToolGateway
from observability.instrumentation import agent_span, chat_span, record_triage, step_span, tool_span

MAX_TURNS: Final = 8

# note: why the code didn't accept a result, and the text for the person who gets the case
Refusal = tuple[ReviewReason, str]

ModelClient = Anthropic | MockAnthropic


class ModelTurn(Contract):
    """One model reply, for whoever watches a run. Nothing may act on it."""

    model: str
    text: str
    tools: list[str]


Watcher = Callable[[ModelTurn], None]


def _nobody(_: ModelTurn) -> None:
    pass


@dataclass(frozen=True)
class Answer:
    result: TriageResult
    lookups: list[LookupCall]
    usage: list[ModelUsage]
    tainted: bool
    review_reason: ReviewReason | None
    # note: before any control changed it. none when the model gave no usable answer
    model_answer: TriageResult | None = None
    # note: only what the model got too. a note that was stopped is saved nowhere
    scan_notes: list[str] = field(default_factory=list)


def _usage(response: Message, settings: Settings) -> ModelUsage:
    usage = response.usage
    return ModelUsage(
        provider=settings.llm_provider,
        model=response.model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_creation_input_tokens=usage.cache_creation_input_tokens or 0,
        cache_read_input_tokens=usage.cache_read_input_tokens or 0,
    )


def _lookup(specialist: Specialist, call: ToolUseBlock, tools: ToolGateway) -> ToolOutcome:
    allowed = [tool["name"] for tool in specialist.tools]
    if call.name not in allowed:
        return ToolError(
            error="invalid_argument",
            message=f"Unknown tool {call.name!r}. Use one of: {', '.join(allowed)}.",
            retryable=False,
        )
    try:
        return tools.lookup(call.name, call.input)
    except Exception:
        # note: the model gets no details, a stack trace could leak paths or data
        return ToolError(
            error="upstream_unavailable", message=f"{call.name} failed.", retryable=True
        )


def _traced_lookup(
    specialist: Specialist,
    event: ExceptionEvent,
    call: ToolUseBlock,
    tools: ToolGateway,
    settings: Settings,
) -> tuple[ToolOutcome, Refusal | None]:
    with tool_span(call.name, call.input, settings.capture_tool_io, call.id) as span:
        outcome = _lookup(specialist, call, tools)
        span.record(outcome)
        # note: compared with what the agent asked for, our own client could have changed it
        wrong = result_mismatch(event, call.name, call.input, outcome)
        if wrong:
            span.reject("tool_result_mismatch", wrong)
            detail = f"{call.name} answered for another {', '.join(wrong)} than was asked for"
            return outcome, ("tool_result_mismatch", detail)
        rules = check_history(event, outcome) if isinstance(outcome, ShipmentHistory) else []
        if rules:
            span.reject("injection_detected", rules)
            detail = f"a scan note of {call.input.get('shipment_id')} matched: {', '.join(rules)}"
            return outcome, ("injection_detected", detail)
        return outcome, None


def _tool_result(call: ToolUseBlock, outcome: ToolOutcome) -> ToolResultBlockParam:
    text = outcome.model_dump_json()
    return {
        "type": "tool_result",
        "tool_use_id": call.id,
        "content": data_block(text) if isinstance(outcome, ShipmentHistory) else text,
        "is_error": isinstance(outcome, ToolError),
    }


class Evidence:
    """The structured results of a run, for the checks that don't trust the model."""

    def __init__(self, event: ExceptionEvent, tools: ToolGateway) -> None:
        self._event, self._tools = event, tools
        self._history: ShipmentHistory | None = None
        self._calendar: dict[tuple[str, dt.date], CustomsCheck] = {}

    def add(self, outcome: ToolOutcome) -> None:
        if isinstance(outcome, CustomsCheck):
            self._calendar[outcome.country_code, outcome.date] = outcome
        elif (
            isinstance(outcome, ShipmentHistory) and outcome.shipment_id == self._event.shipment_id
        ):
            self._history = outcome

    def _check_day(self, country: str, day: dt.date) -> CustomsCheck | ToolError:
        # note: the model may have left this lookup out, so code asks itself
        if (country, day) not in self._calendar:
            asked = {"country_code": country, "date": day.isoformat()}
            try:
                outcome = self._tools.lookup("check_customs_calendar", asked)
            except Exception:
                outcome = ToolError(
                    error="upstream_unavailable", message="lookup failed", retryable=True
                )
            if isinstance(outcome, ToolError):
                return outcome
            wrong = result_mismatch(self._event, "check_customs_calendar", asked, outcome)
            if wrong or not isinstance(outcome, CustomsCheck):
                return ToolError(
                    error="upstream_unavailable", message="wrong result", retryable=False
                )
            self.add(outcome)
        return self._calendar[country, day]

    def against(self, result: TriageResult) -> list[str]:
        if not is_dismissal(result) or self._history is None:
            return []
        with step_span("check_dismissal") as span:
            problems = real_problems(self._event, self._history, self._check_day)
            span.set_attribute("shipdesk.dismissal.refused", bool(problems))
        return problems


_SUBMIT_ALONE: Final = ToolError(
    error="invalid_argument",
    message=f"Read the other results first, then call {SUBMIT_TOOL['name']} on its own.",
    retryable=True,
)


def _first_message(event: ExceptionEvent, priors: Sequence[PriorVerdict]) -> MessageParam:
    # note: the event goes first, the ids in the older verdicts must not be mistaken for it
    parts = [event_prompt(event), as_prompt(priors)]
    return {"role": "user", "content": "\n\n".join(filter(None, parts))}


def triage(
    specialist: Specialist,
    event: ExceptionEvent,
    priors: Sequence[PriorVerdict],
    client: ModelClient,
    settings: Settings,
    tools: ToolGateway,
    *,
    model: str | None = None,
    watch: Watcher = _nobody,
    max_turns: int = MAX_TURNS,
) -> Answer:
    require_anthropic(settings, "Strict tool use")
    lookups: list[LookupCall] = []
    usage: list[ModelUsage] = []
    limits = CallLimits(settings)
    flagged = False
    evidence = Evidence(event, tools)
    notes: list[str] = []
    model_answer: TriageResult | None = None
    taint = Taint()
    taint.event_sent(event)
    messages = [_first_message(event, priors)]
    model = model or settings.model_for("strong")
    system, offered = system_of(specialist, settings), tools_of(specialist)

    def finish(outcome: TriageResult | Refusal) -> Answer:
        if isinstance(outcome, TriageResult):
            if flagged:
                outcome = outcome.model_copy(update={"injection_suspected": True})
            outcome = apply_injection_gate(outcome)
            why: ReviewReason | None = None
            if problems := evidence.against(outcome):
                outcome, why = refuse_dismissal(outcome, problems), "dismissal_refused"
            return Answer(outcome, lookups, usage, bool(taint), why, model_answer, notes)
        reason, detail = outcome
        result = review_result(event, reason, detail)
        if flagged:
            result = result.model_copy(update={"injection_suspected": True})
        return Answer(result, lookups, usage, bool(taint), reason, model_answer, notes)

    for _ in range(max_turns):
        with chat_span(
            settings, model, specialist.max_tokens, messages, tainted=bool(taint)
        ) as chat:
            response = client.messages.create(
                model=model,
                max_tokens=specialist.max_tokens,
                system=system,
                tools=offered,
                # note: auto, because newer models answer a forced choice with a 400
                tool_choice={"type": "auto"},
                messages=messages,
            )
            chat.record(response)
        usage.append(_usage(response, settings))
        calls = [b for b in response.content if isinstance(b, ToolUseBlock)]
        text = "\n".join(b.text for b in response.content if isinstance(b, TextBlock))
        watch(ModelTurn(model=response.model, text=text, tools=[c.name for c in calls]))
        # note: a refused or cut off reply can hold half a call, so check the stop reason first
        if response.stop_reason not in ("tool_use", "end_turn"):
            return finish(("incomplete_response", f"the model stopped with {response.stop_reason}"))
        if response.stop_reason != "tool_use" or not calls:
            return finish(("no_tool_call", "the model did not submit an answer"))
        if len(calls) == 1 and calls[0].name == SUBMIT_TOOL["name"]:
            model_answer = read_answer(calls[0].input)
            return finish(check_answer(event, calls[0].input, lookups))

        early = [c for c in calls if c.name == SUBMIT_TOOL["name"]]
        # note: the answer came too early, but a warning in it still counts
        flagged = flagged or any(c.input.get("injection_suspected") is True for c in early)
        answers = {c.id: _tool_result(c, _SUBMIT_ALONE) for c in early}
        outcomes: list[ToolOutcome] = []
        asked = [c for c in calls if c.name != SUBMIT_TOOL["name"]]
        for group in without_repeats(asked, lambda c: limits.key(c.name, c.input)):
            over: Refusal | None = None
            allowed: list[ToolUseBlock] = []
            for call in group:
                if over := limits.refuse(call.name, call.input):
                    break
                allowed.append(call)
            # note: every tool a specialist has only reads, so the order can't matter
            done = run_parallel(
                lambda c: _traced_lookup(specialist, event, c, tools, settings),
                allowed,
                settings.max_parallel_lookups,
            )
            refused: Refusal | None = None
            for call, (outcome, refusal) in zip(allowed, done, strict=True):
                # note: a rejected result is no evidence either
                failed = isinstance(outcome, ToolError) or refusal is not None
                lookups.append(LookupCall(name=call.name, input=call.input, is_error=failed))
                if failed:
                    limits.failed(call.name, call.input)
                refused = refused or refusal
                if refusal is None:
                    answers[call.id] = _tool_result(call, outcome)
                    outcomes.append(outcome)
                    evidence.add(outcome)
                    own = event.shipment_id
                    if isinstance(outcome, ShipmentHistory) and outcome.shipment_id == own:
                        notes[:] = dict.fromkeys([*notes, *scan_notes(outcome)])
            if stop := refused or over:
                # note: no retry, and the model never gets these results
                return finish(stop)
        results = [answers[c.id] for c in calls]
        # note: send back every block, the api wants the thinking blocks too
        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": results})
        # note: only now, a result that was refused above never got to the model
        for outcome in outcomes:
            taint.result_sent(outcome)

    return finish(("max_turns", f"no answer after {max_turns} turns"))


def routed_triage(
    specialist: Specialist,
    event: ExceptionEvent,
    priors: Sequence[PriorVerdict],
    client: ModelClient,
    settings: Settings,
    tools: ToolGateway,
    *,
    reviewed_before: bool,
    watch: Watcher = _nobody,
) -> tuple[Answer, Route]:
    """Fast model for clear events. The strong one never falls back to it, a run rather stops."""

    def ask(route: Route) -> Answer:
        model = settings.model_for(route.tier)
        return triage(specialist, event, priors, client, settings, tools, model=model, watch=watch)

    route = first_route(event, reviewed_before=reviewed_before)
    # note: with one model for both there is nothing to escalate to
    can_escalate = settings.model_for("fast") != settings.model_for("strong")
    if route.tier == "strong" or not can_escalate:
        return ask(route), route
    try:
        first = ask(route)
    except APIError as exc:
        if not is_outage(exc):
            raise
        route = escalated(route, "fast_unavailable")
        return ask(route), route
    if first.result.recommended_action != "recommend_reroute":
        return first, route
    route = escalated(route, "draft_reroute")
    second = ask(route)
    both = replace(
        second,
        lookups=[*first.lookups, *second.lookups],
        usage=[*first.usage, *second.usage],
        tainted=first.tainted or second.tainted,
        scan_notes=list(dict.fromkeys([*first.scan_notes, *second.scan_notes])),
    )
    return both, route


def make_agent(
    specialist: Specialist,
    client: ModelClient,
    memory: VerdictSource,
    settings: Settings,
    tools: ToolGateway,
) -> Node:
    name = ROUTES[specialist.carrier]

    def agent(state: TriageState) -> TriageState:
        event = state["event"]
        with agent_span(name, f"shipdesk.{name}", specialist.version) as span:
            priors = recall(memory, event)
            answer, route = routed_triage(
                specialist,
                event,
                priors,
                client,
                settings,
                tools,
                reviewed_before=memory.needed_review(event.shipment_id),
                watch=get_stream_writer(),
            )
            record_triage(span, answer.result)
            span.set_attributes(
                {
                    "shipdesk.memory.prior_verdicts": len(priors),
                    "shipdesk.run.tainted": answer.tainted,
                    "shipdesk.triage.review_reason": answer.review_reason or "none",
                    "shipdesk.route.tier": route.tier,
                    "shipdesk.route.reasons": route.reasons,
                    "shipdesk.route.model": answer.usage[-1].model,
                }
            )
        finding = CarrierFinding(
            carrier=specialist.carrier,
            lookups=answer.lookups,
            prior_verdicts=priors,
            result=answer.result,
            review_reason=answer.review_reason,
            scan_notes=answer.scan_notes,
            model_answer=answer.model_answer,
            route=route,
        )
        return {
            "carrier_findings": [finding],
            "triage_result": answer.result,
            "tainted": answer.tainted,
            "model_used": answer.usage[-1].model,
            "usage": answer.usage,
        }

    return agent


def carrier_agents(
    client: ModelClient,
    memory: VerdictSource,
    settings: Settings,
    tools: ToolGateway,
    specialists: Mapping[CarrierId, Specialist] = SPECIALISTS,
) -> dict[CarrierNode, Node]:
    return {
        ROUTES[carrier]: make_agent(specialist, client, memory, settings, tools)
        for carrier, specialist in specialists.items()
    }
