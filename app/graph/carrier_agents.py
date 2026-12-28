"""One tool loop for all three specialists. They differ in prompt and tools only."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from anthropic import Anthropic
from anthropic.types import (
    Message,
    MessageParam,
    ToolResultBlockParam,
    ToolUseBlock,
)
from shipdesk_core.answers import LookupCall, ReviewReason, check_answer, review_result
from shipdesk_core.llm import MockAnthropic
from shipdesk_core.policy import apply_injection_gate, result_mismatch
from shipdesk_core.providers import require_anthropic
from shipdesk_core.schemas import (
    CarrierId,
    ExceptionEvent,
    ShipmentHistory,
    ToolError,
    TriageResult,
)
from shipdesk_core.settings import Settings
from shipdesk_core.specialists import SPECIALISTS, Specialist, event_prompt
from shipdesk_core.strict import SUBMIT_TOOL
from shipdesk_core.tools import ToolOutcome
from shipdesk_core.untrusted import check_history, data_block

from app.graph.state import (
    CarrierFinding,
    ModelUsage,
    Node,
    PriorVerdict,
    TriageState,
)
from app.graph.supervisor import ROUTES, CarrierNode
from app.memory.store import VerdictSource, as_prompt, recall
from app.security.limits import CallLimits
from app.security.taint import Taint
from app.tools.gateway import ToolGateway
from observability.instrumentation import agent_span, chat_span, record_triage, tool_span

MAX_TURNS: Final = 8

# note: why the code didn't accept a result, and the text for the person who gets the case
Refusal = tuple[ReviewReason, str]

ModelClient = Anthropic | MockAnthropic


@dataclass(frozen=True)
class Answer:
    result: TriageResult
    lookups: list[LookupCall]
    usage: list[ModelUsage]
    tainted: bool
    review_reason: ReviewReason | None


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
    max_turns: int = MAX_TURNS,
) -> Answer:
    require_anthropic(settings, "Strict tool use")
    lookups: list[LookupCall] = []
    usage: list[ModelUsage] = []
    limits = CallLimits(settings)
    flagged = False
    taint = Taint()
    taint.event_sent(event)
    messages = [_first_message(event, priors)]
    model = settings.model_for("strong")

    def finish(outcome: TriageResult | Refusal) -> Answer:
        if isinstance(outcome, TriageResult):
            if flagged:
                outcome = outcome.model_copy(update={"injection_suspected": True})
            return Answer(apply_injection_gate(outcome), lookups, usage, bool(taint), None)
        reason, detail = outcome
        result = review_result(event, reason, detail)
        if flagged:
            result = result.model_copy(update={"injection_suspected": True})
        return Answer(result, lookups, usage, bool(taint), reason)

    for _ in range(max_turns):
        with chat_span(
            settings, model, specialist.max_tokens, messages, tainted=bool(taint)
        ) as chat:
            response = client.messages.create(
                model=model,
                max_tokens=specialist.max_tokens,
                system=specialist.system,
                tools=[*specialist.tools, SUBMIT_TOOL],
                # note: auto, because newer models answer a forced choice with a 400
                tool_choice={"type": "auto"},
                messages=messages,
            )
            chat.record(response)
        usage.append(_usage(response, settings))
        calls = [b for b in response.content if isinstance(b, ToolUseBlock)]
        # note: a refused or cut off reply can hold half a call, so check the stop reason first
        if response.stop_reason not in ("tool_use", "end_turn"):
            return finish(("incomplete_response", f"the model stopped with {response.stop_reason}"))
        if response.stop_reason != "tool_use" or not calls:
            return finish(("no_tool_call", "the model did not submit an answer"))
        if len(calls) == 1 and calls[0].name == SUBMIT_TOOL["name"]:
            return finish(check_answer(event, calls[0].input, lookups))

        results: list[ToolResultBlockParam] = []
        outcomes: list[ToolOutcome] = []
        for call in calls:
            if call.name == SUBMIT_TOOL["name"]:
                results.append(_tool_result(call, _SUBMIT_ALONE))
                # note: the answer came too early, but a warning in it still counts
                flagged = flagged or call.input.get("injection_suspected") is True
                continue
            if over := limits.refuse(call.name, call.input):
                return finish(over)
            outcome, refusal = _traced_lookup(specialist, event, call, tools, settings)
            # note: a rejected result is no evidence either
            failed = isinstance(outcome, ToolError) or refusal is not None
            lookups.append(LookupCall(name=call.name, input=call.input, is_error=failed))
            if failed:
                limits.failed(call.name, call.input)
            if refusal:
                # note: no retry, and the model never gets this result
                return finish(refusal)
            results.append(_tool_result(call, outcome))
            outcomes.append(outcome)
        # note: send back every block, the api wants the thinking blocks too
        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": results})
        # note: only now, a result that was refused above never got to the model
        for outcome in outcomes:
            taint.result_sent(outcome)

    return finish(("max_turns", f"no answer after {max_turns} turns"))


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
            answer = triage(specialist, event, priors, client, settings, tools)
            record_triage(span, answer.result)
            span.set_attributes(
                {
                    "shipdesk.memory.prior_verdicts": len(priors),
                    "shipdesk.run.tainted": answer.tainted,
                    "shipdesk.triage.review_reason": answer.review_reason or "none",
                }
            )
        finding = CarrierFinding(
            carrier=specialist.carrier,
            lookups=answer.lookups,
            prior_verdicts=priors,
            result=answer.result,
            review_reason=answer.review_reason,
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
