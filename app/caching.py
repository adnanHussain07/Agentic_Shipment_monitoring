"""The part of every request that never changes, marked so the API can cache it."""

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Final

from anthropic import APIError
from anthropic.types import Message, TextBlockParam, ToolParam
from shipdesk_core.metering import BudgetExceeded, Purpose
from shipdesk_core.providers import require_anthropic
from shipdesk_core.settings import Settings
from shipdesk_core.specialists import SPECIALISTS, Specialist
from shipdesk_core.strict import SUBMIT_TOOL

if TYPE_CHECKING:
    from app.graph.carrier_agents import ModelClient

logger = logging.getLogger(__name__)

# note: a shorter prefix is not cached and the api gives no error. haiku 5.5, checked 2026-12-29
MIN_CACHE_TOKENS: Final = 512
PREWARM_REASONS: Final = (
    "Loads the prompt and tools of one specialist into the cache before the first real request.",
)


def tools_of(specialist: Specialist) -> list[ToolParam]:
    return [*specialist.tools, SUBMIT_TOOL]


def system_of(specialist: Specialist, settings: Settings) -> str | list[TextBlockParam]:
    if not settings.prompt_cache:
        return specialist.system
    # note: the api puts the tools before the system prompt, so this one mark covers both
    return [{"type": "text", "text": specialist.system, "cache_control": {"type": "ephemeral"}}]


def prewarm_purpose(run_reason: str) -> Purpose:
    return Purpose(
        run_name="cache pre-warm",
        run_reason=run_reason,
        case="all specialists",
        step="cache pre-warm",
        reasons=PREWARM_REASONS,
    )


def prewarm(
    client: "ModelClient",
    settings: Settings,
    specialists: Iterable[Specialist] = tuple(SPECIALISTS.values()),
) -> list[Message]:
    """One request without an answer per specialist and model. A failure only costs the speed-up."""
    if not settings.prompt_cache:
        return []
    require_anthropic(settings, "Prompt caching")
    replies: list[Message] = []
    for model in dict.fromkeys([settings.model_for("fast"), settings.model_for("strong")]):
        for specialist in specialists:
            try:
                reply = client.messages.create(
                    model=model,
                    max_tokens=0,
                    system=system_of(specialist, settings),
                    tools=tools_of(specialist),
                    tool_choice={"type": "auto"},
                    messages=[{"role": "user", "content": "warmup"}],
                )
            except (APIError, BudgetExceeded) as exc:
                logger.warning("the cache was not pre-warmed: %s", type(exc).__name__)
                return replies
            replies.append(reply)
    return replies
