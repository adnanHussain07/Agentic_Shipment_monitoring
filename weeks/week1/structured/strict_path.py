"""Path A: the API's grammar guarantees the shape, so a bad reply is never retried."""

from typing import Final

from anthropic import Anthropic
from anthropic.types import ToolParam, ToolUseBlock
from pydantic import ValidationError
from shipdesk_core.providers import require_anthropic
from shipdesk_core.schemas import TriageResult
from shipdesk_core.settings import Settings

from weeks.week1.raw_loop.python.agent import MAX_TOKENS, NeedsHumanReview
from weeks.week1.structured.evidence import (
    FINAL_SYSTEM,
    TOOL_CHOICE,
    Evidence,
    final_messages,
    review_reason,
)
from weeks.week1.structured.schema import strict_schema

SUBMIT_TOOL: Final[ToolParam] = {
    "name": "submit_triage_result",
    "description": "Submit the final triage recommendation for the exception event.",
    "input_schema": strict_schema(TriageResult),
    "strict": True,
}


def triage_strict(evidence: Evidence, client: Anthropic) -> TriageResult | NeedsHumanReview:
    settings = Settings()
    require_anthropic(settings, "Strict tool use")
    reply = client.messages.create(
        model=settings.model_for("strong"),
        max_tokens=MAX_TOKENS,
        system=FINAL_SYSTEM,
        tools=[SUBMIT_TOOL],
        tool_choice=TOOL_CHOICE,
        messages=final_messages(evidence),
    )
    call = next((b for b in reply.content if isinstance(b, ToolUseBlock)), None)
    # note: a refused or cut off reply can hold half a call, so check the stop reason first
    if call and call.name == SUBMIT_TOOL["name"] and reply.stop_reason == "tool_use":
        try:
            # note: strict mode doesn't enforce the confidence range or the text length
            return TriageResult.model_validate(call.input)
        except ValidationError:
            pass
    return NeedsHumanReview(reason=review_reason(reply), turns=1, stop_reason=reply.stop_reason)
