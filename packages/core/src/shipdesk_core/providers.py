"""What differs between LLM providers, kept out of the agent code."""

import time
from collections.abc import Iterator, Mapping
from typing import Any, Final

from anthropic import (
    APIRequest,
    APIResponse,
    AsyncAPIResponse,
    AsyncCallNext,
    CallNext,
    Middleware,
)

from shipdesk_core.settings import Settings

OPENROUTER_BASE_URL: Final = "https://openrouter.ai/api"
# note: the free limit is per minute, so a longer wait means the daily quota is gone
MAX_WAIT_SECONDS: Final = 60.0
DEFAULT_WAIT_SECONDS: Final = 15.0


class ClaudeOnlyError(ValueError):
    """Raised instead of letting another provider ignore the feature."""

    def __init__(self, feature: str) -> None:
        super().__init__(f"{feature} requires LLM_PROVIDER=anthropic")


def require_anthropic(settings: Settings, feature: str) -> None:
    if settings.llm_provider != "anthropic":
        raise ClaudeOnlyError(feature)


def _blocks(body: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    """Every place the API takes a cache marker; tool inputs are data, so they don't count."""
    yield body
    yield from body.get("tools") or []
    contents = [body.get("system"), *(m.get("content") for m in body.get("messages") or [])]
    for content in contents:
        for block in content if isinstance(content, list) else []:
            if isinstance(block, Mapping):
                yield block


def check_request(body: object) -> None:
    if not isinstance(body, Mapping):
        return
    if any(tool.get("strict") for tool in body.get("tools") or []):
        raise ClaudeOnlyError("Strict tool use")
    if any(block.get("cache_control") for block in _blocks(body)):
        raise ClaudeOnlyError("Prompt caching")


def rate_limit_wait(headers: Mapping[str, str], now: float) -> float:
    for name, offset, scale in (("retry-after", 0.0, 1.0), ("x-ratelimit-reset", now, 1000.0)):
        try:
            return max(1.0, float(headers[name]) / scale - offset)
        except (KeyError, ValueError):
            continue
    return DEFAULT_WAIT_SECONDS


class OpenRouterMiddleware(Middleware):
    """Reject Claude-only features and turn OpenRouter's 429s into waits the SDK understands."""

    @staticmethod
    def _steer_retry(response: APIResponse[Any] | AsyncAPIResponse[Any]) -> None:
        if response.status_code != 429:
            return
        # note: the sdk reads these two headers when it decides about a retry
        headers = response.http_response.headers
        wait = rate_limit_wait(headers, time.time())
        headers["retry-after"] = f"{wait:.1f}"
        if wait > MAX_WAIT_SECONDS:
            headers["x-should-retry"] = "false"

    def handle(self, request: APIRequest, call_next: CallNext) -> APIResponse[Any]:
        check_request(request.json)
        response = call_next(request)
        self._steer_retry(response)
        return response

    async def handle_async(
        self, request: APIRequest, call_next: AsyncCallNext
    ) -> AsyncAPIResponse[Any]:
        check_request(request.json)
        response = await call_next(request)
        self._steer_retry(response)
        return response
