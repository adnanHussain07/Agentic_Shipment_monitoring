"""One tool loop for all three specialists. They differ in prompt and tools only."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, get_args

from anthropic import Anthropic
from anthropic.types import (
    Message,
    MessageParam,
    ToolResultBlockParam,
    ToolUseBlock,
)
from shipdesk_core.answers import LookupCall, ReviewReason, check_answer, review_result
from shipdesk_core.llm import MockAnthropic
from shipdesk_core.policy import has_text, is_untrusted
from shipdesk_core.providers import require_anthropic
from shipdesk_core.schemas import (
    CarrierId,
    ExceptionEvent,
    ToolError,
    TriageResult,
)
from shipdesk_core.settings import Settings
from shipdesk_core.specialists import SPECIALISTS, Specialist, event_prompt
from shipdesk_core.strict import SUBMIT_TOOL
from shipdesk_core.tools import ToolOutcome

from app.graph.state import (
    CarrierFinding,
    ModelUsage,
    Node,
    PriorVerdict,
    TriageState,
)
from app.graph.supervisor import ROUTES, CarrierNode
from app.memory.store import VerdictSource, as_prompt, recall
from app.tools.gateway import ToolGateway

MAX_TURNS: Final = 8
# note: thinking counts towards this limit, so a small one can cut the answer off
MAX_TOKENS: Final = 16_000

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


def _tool_result(call: ToolUseBlock, outcome: ToolOutcome) -> ToolResultBlockParam:
    return {
        "type": "tool_result",
        "tool_use_id": call.id,
        "content": outcome.model_dump_json(),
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
    tainted = has_text(event.raw_payload.notes)
    messages = [_first_message(event, priors)]

    def finish(outcome: TriageResult | tuple[ReviewReason, str]) -> Answer:
        if isinstance(outcome, TriageResult):
            return Answer(outcome, lookups, usage, tainted, None)
        reason, detail = outcome
        return Answer(review_result(event, reason, detail), lookups, usage, tainted, reason)

    for _ in range(max_turns):
        response = client.messages.create(
            model=settings.model_for("strong"),
            max_tokens=MAX_TOKENS,
            system=specialist.system,
            tools=[*specialist.tools, SUBMIT_TOOL],
            # note: auto, because newer models answer a forced choice with a 400
            tool_choice={"type": "auto"},
            messages=messages,
        )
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
        for call in calls:
            if call.name == SUBMIT_TOOL["name"]:
                results.append(_tool_result(call, _SUBMIT_ALONE))
                continue
            outcome = _lookup(specialist, call, tools)
            tainted = tainted or is_untrusted(outcome)
            lookups.append(
                LookupCall(
                    name=call.name, input=call.input, is_error=isinstance(outcome, ToolError)
                )
            )
            results.append(_tool_result(call, outcome))
        # note: send back every block, the api wants the thinking blocks too
        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": results})

    return finish(("max_turns", f"no answer after {max_turns} turns"))


def make_agent(
    carrier: CarrierId,
    client: ModelClient,
    memory: VerdictSource,
    settings: Settings,
    tools: ToolGateway,
) -> Node:
    specialist = SPECIALISTS[carrier]

    def agent(state: TriageState) -> TriageState:
        event = state["event"]
        priors = recall(memory, event)
        answer = triage(specialist, event, priors, client, settings, tools)
        finding = CarrierFinding(
            carrier=carrier,
            lookups=answer.lookups,
            prior_verdicts=priors,
            result=answer.result,
            review_reason=answer.review_reason,
        )
        return {
            "carrier_findings": [finding],
            "triage_result": answer.result,
            # note: once tainted, always tainted
            "tainted": state.get("tainted", False) or answer.tainted,
            "model_used": answer.usage[-1].model,
            "usage": answer.usage,
        }

    return agent


def carrier_agents(
    client: ModelClient, memory: VerdictSource, settings: Settings, tools: ToolGateway
) -> dict[CarrierNode, Node]:
    return {
        ROUTES[carrier]: make_agent(carrier, client, memory, settings, tools)
        for carrier in get_args(CarrierId)
    }
