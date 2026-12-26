"""Path B: instructor checks each reply with Pydantic and sends the errors back to the model."""

from typing import Any, Final, cast

import instructor
from anthropic import Anthropic
from anthropic.types import Message
from instructor.core import IncompleteOutputException, InstructorRetryException
from pydantic import ValidationError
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

MAX_RETRIES: Final = 2


def _give_up(reply: object, turns: int) -> NeedsHumanReview:
    if not isinstance(reply, Message):
        raise TypeError("instructor gave no reply to explain the failure")
    return NeedsHumanReview(reason=review_reason(reply), turns=turns, stop_reason=reply.stop_reason)


def triage_instructor(evidence: Evidence, client: Anthropic) -> TriageResult | NeedsHumanReview:
    patched = instructor.from_anthropic(client, mode=instructor.Mode.TOOLS)
    replies: list[Message] = []
    patched.on("completion:response", replies.append)
    try:
        answer = patched.messages.create(
            model=Settings().model_for("strong"),
            max_tokens=MAX_TOKENS,
            system=FINAL_SYSTEM,
            # note: instructor's own default still forces the tool on some models that reject it
            tool_choice=TOOL_CHOICE,
            # note: instructor types this for openai, but passes it through as it is
            messages=cast(list[Any], final_messages(evidence)),
            response_model=TriageResult,
            max_retries=MAX_RETRIES,
        )
    except InstructorRetryException as exc:
        # note: an api error also ends up here, and an outage is not a bad answer
        if exc.__cause__ and not isinstance(exc.__cause__, ValidationError):
            raise exc.__cause__ from None
        return _give_up(exc.last_completion, exc.n_attempts)
    except IncompleteOutputException as exc:
        return _give_up(exc.last_completion, 1)
    # note: instructor doesn't check the stop reason, a refused reply can still hold a full call
    if replies[-1].stop_reason != "tool_use":
        return _give_up(replies[-1], len(replies))
    # note: instructor returns its own subclass, callers should get the shared model
    return TriageResult.model_validate(answer.model_dump())
