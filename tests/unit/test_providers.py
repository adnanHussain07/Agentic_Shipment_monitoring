import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from anthropic import Anthropic, AsyncAnthropic, RateLimitError
from pydantic import SecretStr
from shipdesk_core import llm, metering
from shipdesk_core.llm import MAX_RETRIES, MockAnthropic, get_async_client, get_client
from shipdesk_core.metering import Meter, Purpose, live_meter
from shipdesk_core.providers import (
    DEFAULT_WAIT_SECONDS,
    ClaudeOnlyError,
    rate_limit_wait,
    require_anthropic,
)
from shipdesk_core.settings import Settings
from shipdesk_core.tools import TOOLS

Handler = Callable[[httpx2.Request], httpx2.Response]
REPLY = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "some/model:free",
    "content": [{"type": "text", "text": "ok"}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 1, "output_tokens": 1},
}
CACHED = {"type": "text", "text": "x", "cache_control": {"type": "ephemeral"}}
USER = [{"role": "user", "content": "hi"}]


def live(provider: str, **extra: Any) -> Settings:
    return Settings(
        llm_mode="live",
        llm_provider=provider,
        anthropic_api_key=SecretStr("anthropic-test-key"),
        openrouter_api_key=SecretStr("openrouter-test-key"),
        **extra,
    )


@pytest.fixture(autouse=True)
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waited: list[float] = []
    monkeypatch.setattr("time.sleep", waited.append)
    # note: the meter refuses a model without a price
    monkeypatch.setitem(metering.PRICES, "m", (0.0, 0.0, 0.0, 0.0))
    return waited


def meter(settings: Settings) -> Meter | None:
    why = Purpose(run_name="test", run_reason="Nothing here reaches a real model", case="EV-0001")
    return live_meter(settings, why, run_id="r")


def wired(settings: Settings, handler: Handler) -> Anthropic:
    client = get_client(settings, meter(settings))
    assert isinstance(client, Anthropic)
    return client.with_options(http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))


def send(client: Anthropic, **extra: Any) -> Any:
    return client.messages.create(**{"model": "m", "max_tokens": 10, "messages": USER, **extra})


@pytest.mark.parametrize(
    ("provider", "host"), [("anthropic", "api.anthropic.com"), ("openrouter", "openrouter.ai")]
)
def test_each_provider_only_gets_its_own_key(
    provider: str, host: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # note: stray shell variables must not redirect a request or swap the key
    monkeypatch.setenv("ANTHROPIC_API_KEY", "shell-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "shell-token")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.invalid")
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=REPLY)

    send(wired(live(provider), handler))
    assert seen[0].url.host == host
    assert seen[0].url.path.endswith("/v1/messages")
    assert seen[0].headers["authorization"] == f"Bearer {provider}-test-key"
    assert "x-api-key" not in seen[0].headers


def test_models_follow_the_provider() -> None:
    claude = live("anthropic", model_fast="f", model_strong="s")
    assert (claude.model_for("fast"), claude.model_for("strong")) == ("f", "s")
    other = live("openrouter")
    for tier in ("fast", "strong"):
        assert other.model_for(tier).endswith(":free")


@pytest.mark.parametrize("provider", ["anthropic", "openrouter"])
def test_a_missing_key_names_the_right_variable(provider: str) -> None:
    empty = {"anthropic_api_key": None, "openrouter_api_key": None}
    with pytest.raises(ValueError, match=f"{provider.upper()}_API_KEY"):
        get_client(live(provider).model_copy(update=empty))


def limited(headers: dict[str, str], calls: list[int]) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(1)
        error = {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}
        return httpx2.Response(429, headers=headers, json=error)

    return handler


def test_rate_limit_retries_are_capped_and_wait_as_told(sleeps: list[float]) -> None:
    calls: list[int] = []
    with pytest.raises(RateLimitError):
        send(wired(live("openrouter"), limited({"retry-after": "7"}, calls)))
    assert len(calls) == MAX_RETRIES + 1
    assert sleeps == [7.0] * MAX_RETRIES


def test_a_used_up_daily_quota_is_not_retried(
    sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shipdesk_core.providers.time.time", lambda: 1_000.0)
    calls: list[int] = []
    tomorrow = str((1_000 + 3_600) * 1_000)
    with pytest.raises(RateLimitError):
        send(wired(live("openrouter"), limited({"x-ratelimit-reset": tomorrow}, calls)))
    assert len(calls) == 1
    assert sleeps == []


def test_wait_comes_from_the_best_header() -> None:
    assert rate_limit_wait({"retry-after": "5", "x-ratelimit-reset": "90000"}, 60.0) == 5.0
    assert rate_limit_wait({"x-ratelimit-reset": "90000"}, 60.0) == 30.0
    assert rate_limit_wait({"x-ratelimit-reset": "1000"}, 60.0) == 1.0
    assert rate_limit_wait({"x-ratelimit-reset": "soon"}, 60.0) == DEFAULT_WAIT_SECONDS
    assert rate_limit_wait({}, 60.0) == DEFAULT_WAIT_SECONDS


CLAUDE_ONLY = [
    ({"tools": [{**TOOLS[0], "strict": True}]}, "Strict tool use"),
    ({"cache_control": {"type": "ephemeral"}}, "Prompt caching"),
    ({"system": [CACHED]}, "Prompt caching"),
    ({"tools": [{**TOOLS[0], "cache_control": {"type": "ephemeral"}}]}, "Prompt caching"),
    ({"messages": [{"role": "user", "content": [CACHED]}]}, "Prompt caching"),
]


@pytest.mark.parametrize(("extra", "feature"), CLAUDE_ONLY)
def test_claude_only_features_fail_before_anything_is_sent(
    extra: dict[str, Any], feature: str
) -> None:
    sent: list[bytes] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.content)
        return httpx2.Response(200, json=REPLY)

    message = f"{feature} requires LLM_PROVIDER=anthropic"
    with pytest.raises(ClaudeOnlyError, match=message):
        send(wired(live("openrouter"), handler), **extra)
    assert sent == []
    send(wired(live("anthropic"), handler), **extra)
    assert len(sent) == 1


async def test_the_async_client_has_the_same_guard() -> None:
    client = get_async_client(live("openrouter"), meter(live("openrouter")))
    assert isinstance(client, AsyncAnthropic)
    with pytest.raises(ClaudeOnlyError):
        await client.messages.create(
            model="m", max_tokens=10, messages=[{"role": "user", "content": [CACHED]}]
        )


def test_plain_tool_use_goes_through_openrouter() -> None:
    bodies: list[Any] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(200, json=REPLY)

    send(wired(live("openrouter"), handler), tools=TOOLS)
    assert [t["name"] for t in bodies[0]["tools"]] == [t["name"] for t in TOOLS]


def test_mock_mode_ignores_the_provider() -> None:
    assert isinstance(get_client(Settings(llm_provider="openrouter")), MockAnthropic)
    assert llm.MAX_RETRIES == 2


def test_the_feature_check_for_code_outside_the_client() -> None:
    require_anthropic(live("anthropic"), "The Agent SDK")
    with pytest.raises(ClaudeOnlyError, match="The Agent SDK requires LLM_PROVIDER=anthropic"):
        require_anthropic(live("openrouter"), "The Agent SDK")
