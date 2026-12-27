"""One tool loop for all three specialists. They differ in prompt and tools only."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, get_args

from anthropic import Anthropic
from anthropic.types import (
    Message,
    MessageParam,
    ToolParam,
    ToolResultBlockParam,
    ToolUseBlock,
)
from pydantic import ValidationError
from shipdesk_core.llm import MockAnthropic
from shipdesk_core.prompts import TRIAGE_SYSTEM
from shipdesk_core.providers import require_anthropic
from shipdesk_core.schemas import (
    CarrierId,
    CustomsCheck,
    ExceptionEvent,
    ShipmentHistory,
    ToolError,
    TriageResult,
)
from shipdesk_core.settings import Settings
from shipdesk_core.strict import SUBMIT_TOOL
from shipdesk_core.tools import TOOLS, call_tool

from app.graph.policy import apply_injection_gate, has_text, is_untrusted
from app.graph.state import (
    CarrierFinding,
    LookupCall,
    ModelUsage,
    Node,
    PriorVerdict,
    ReviewReason,
    TriageState,
)
from app.graph.supervisor import ROUTES, CarrierNode
from app.memory.store import VerdictSource, as_prompt, recall

PROMPTS: Final = Path(__file__).parent / "prompts"
MAX_TURNS: Final = 8
# note: thinking counts towards this limit, so a small one can cut the answer off
MAX_TOKENS: Final = 16_000

ModelClient = Anthropic | MockAnthropic


@dataclass(frozen=True)
class Specialist:
    carrier: CarrierId
    system: str
    tools: tuple[ToolParam, ...]


@dataclass(frozen=True)
class Answer:
    result: TriageResult
    lookups: list[LookupCall]
    usage: list[ModelUsage]
    tainted: bool
    review_reason: ReviewReason | None


def _specialist(carrier: CarrierId, prompt: str, *tool_names: str) -> Specialist:
    parts = [
        (PROMPTS / f"{name}.md").read_text(encoding="utf-8") for name in ("specialist", prompt)
    ]
    return Specialist(
        carrier=carrier,
        system="\n\n".join([TRIAGE_SYSTEM, *(part.strip() for part in parts)]),
        tools=tuple(tool for tool in TOOLS if tool["name"] in tool_names),
    )


SPECIALISTS: Final[dict[CarrierId, Specialist]] = {
    "dhl": _specialist("dhl", "dhl", "get_shipment_history", "check_customs_calendar"),
    "maersk": _specialist("maersk", "maersk", "get_shipment_history", "check_customs_calendar"),
    # note: road inside the EU, there is no customs to check
    "regional_ground": _specialist("regional_ground", "regional", "get_shipment_history"),
}


def _review(event: ExceptionEvent, reason: ReviewReason, detail: str) -> TriageResult:
    return TriageResult(
        shipment_id=event.shipment_id,
        exception_type="other",
        is_false_positive=False,
        confidence=0.0,
        recommended_action="needs_human_review",
        reasoning=f"There is no answer that can be trusted: {detail}.",
        evidence=[f"{reason}: {detail}"],
    )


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


def _lookup(
    specialist: Specialist, call: ToolUseBlock
) -> ShipmentHistory | CustomsCheck | ToolError:
    allowed = [tool["name"] for tool in specialist.tools]
    if call.name not in allowed:
        return ToolError(
            error="invalid_argument",
            message=f"Unknown tool {call.name!r}. Use one of: {', '.join(allowed)}.",
            retryable=False,
        )
    try:
        return call_tool(call.name, call.input)
    except Exception:
        # note: the model gets no details, a stack trace could leak paths or data
        return ToolError(
            error="upstream_unavailable", message=f"{call.name} failed.", retryable=True
        )


def _tool_result(
    call: ToolUseBlock, outcome: ShipmentHistory | CustomsCheck | ToolError
) -> ToolResultBlockParam:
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
    parts = [f"Triage this exception event:\n{event.model_dump_json()}", as_prompt(priors)]
    return {"role": "user", "content": "\n\n".join(filter(None, parts))}


def _is_own_history(lookup: LookupCall, event: ExceptionEvent) -> bool:
    return (
        lookup.name == "get_shipment_history"
        and not lookup.is_error
        and lookup.input.get("shipment_id") == event.shipment_id
    )


def _read_submission(
    event: ExceptionEvent, call: ToolUseBlock, lookups: Sequence[LookupCall]
) -> TriageResult | tuple[ReviewReason, str]:
    try:
        # note: strict mode doesn't enforce the confidence range or the text length
        result = TriageResult.model_validate(call.input)
    except ValidationError:
        return "invalid_output", "the submitted answer broke the schema"
    if result.shipment_id != event.shipment_id:
        return "wrong_shipment", f"the answer was about {result.shipment_id}"
    # note: without this, a verdict could rest on memory or on the event text alone
    if result.recommended_action != "needs_human_review":
        if all(c.is_error for c in lookups):
            return "no_successful_lookup", "no lookup returned data to support the answer"
        # note: another shipment or the calendar says nothing about this one
        if not any(_is_own_history(c, event) for c in lookups):
            return "no_shipment_history", f"the history of {event.shipment_id} was never read"
    return apply_injection_gate(result)


def triage(
    specialist: Specialist,
    event: ExceptionEvent,
    priors: Sequence[PriorVerdict],
    client: ModelClient,
    settings: Settings,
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
        return Answer(_review(event, reason, detail), lookups, usage, tainted, reason)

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
            return finish(_read_submission(event, calls[0], lookups))

        results: list[ToolResultBlockParam] = []
        for call in calls:
            if call.name == SUBMIT_TOOL["name"]:
                results.append(_tool_result(call, _SUBMIT_ALONE))
                continue
            outcome = _lookup(specialist, call)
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
    carrier: CarrierId, client: ModelClient, memory: VerdictSource, settings: Settings
) -> Node:
    specialist = SPECIALISTS[carrier]

    def agent(state: TriageState) -> TriageState:
        event = state["event"]
        priors = recall(memory, event)
        answer = triage(specialist, event, priors, client, settings)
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
    client: ModelClient, memory: VerdictSource, settings: Settings
) -> dict[CarrierNode, Node]:
    return {
        ROUTES[carrier]: make_agent(carrier, client, memory, settings)
        for carrier in get_args(CarrierId)
    }
