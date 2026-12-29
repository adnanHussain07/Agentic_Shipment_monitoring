"""The ReAct loop with no framework, to see what the frameworks take care of."""

import argparse
import datetime as dt
import io
import sys
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

from anthropic import Anthropic, APIError
from anthropic.types import (
    Message,
    MessageParam,
    StopReason,
    TextBlock,
    ToolResultBlockParam,
    ToolUseBlock,
)
from shipdesk_core.fixtures import load_events
from shipdesk_core.llm import MockAnthropic, get_client
from shipdesk_core.metering import (
    BudgetExceeded,
    Purpose,
    add_reason_option,
    checked_reason,
    live_meter,
)
from shipdesk_core.paths import repo_root
from shipdesk_core.prompts import TRIAGE_SYSTEM
from shipdesk_core.schemas import Contract, ExceptionEvent, ToolError
from shipdesk_core.settings import Settings
from shipdesk_core.tools import TOOLS, call_tool

LOG_PATH = repo_root() / "data" / "week1_raw_loop.jsonl"
# note: thinking counts towards this limit, so a small one can cut the answer off
MAX_TOKENS = 16_000

ToolObserver = Callable[[Sequence[ToolUseBlock], Sequence[ToolResultBlockParam]], None]

SYSTEM = TRIAGE_SYSTEM


class NeedsHumanReview(Contract):
    """What the caller gets when there is no answer it can trust."""

    status: Literal["needs_human_review"] = "needs_human_review"
    reason: Literal["max_turns", "incomplete_response", "no_tool_call", "invalid_output"]
    turns: int
    stop_reason: StopReason | None


class TurnLog(Contract):
    """One log line. No message text, so no customer data ends up in the file."""

    run_id: str
    event_id: str
    logged_at: dt.datetime
    mode: Literal["mock", "live"]
    provider: Literal["anthropic", "openrouter"]
    model: str
    turn: int
    role: Literal["assistant"] = "assistant"
    stop_reason: StopReason | None
    tools: list[str]
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int


def check_tool_results(
    calls: Sequence[ToolUseBlock], results: Sequence[ToolResultBlockParam]
) -> None:
    """Catch a pairing bug here, before the API rejects the whole request."""
    expected = [call.id for call in calls]
    actual = [result["tool_use_id"] for result in results]
    if actual != expected:
        raise ValueError(f"tool_result ids {actual} do not match tool_use ids {expected}")


def run_tool(call: ToolUseBlock) -> ToolResultBlockParam:
    try:
        outcome = call_tool(call.name, call.input)
    except Exception:
        # note: the model gets no details, a stack trace could leak paths or data
        outcome = ToolError(
            error="upstream_unavailable", message=f"{call.name} failed.", retryable=True
        )
    return {
        "type": "tool_result",
        "tool_use_id": call.id,
        "content": outcome.model_dump_json(),
        "is_error": isinstance(outcome, ToolError),
    }


def _log_turn(path: Path, entry: TurnLog) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(entry.model_dump_json() + "\n")


def _final_text(response: Message) -> str:
    return "\n".join(b.text for b in response.content if isinstance(b, TextBlock)).strip()


def run_agent(
    event: ExceptionEvent,
    max_turns: int = 8,
    *,
    client: Anthropic | MockAnthropic | None = None,
    log_path: Path | None = None,
    on_tools: ToolObserver | None = None,
) -> str | NeedsHumanReview:
    settings = Settings()
    client = client or get_client(settings)
    run_id = uuid.uuid4().hex
    stop_reason: StopReason | None = None
    messages: list[MessageParam] = [
        {"role": "user", "content": f"Triage this exception event:\n{event.model_dump_json()}"}
    ]

    for turn in range(1, max_turns + 1):
        response = client.messages.create(
            model=settings.model_for("strong"),
            max_tokens=MAX_TOKENS,
            system=SYSTEM,
            tools=TOOLS,
            messages=messages,
        )
        stop_reason = response.stop_reason
        calls = [b for b in response.content if isinstance(b, ToolUseBlock)]
        _log_turn(
            log_path or LOG_PATH,
            TurnLog(
                run_id=run_id,
                event_id=event.event_id,
                logged_at=dt.datetime.now(dt.UTC),
                mode="mock" if isinstance(client, MockAnthropic) else settings.llm_mode,
                provider=settings.llm_provider,
                model=response.model,
                turn=turn,
                stop_reason=stop_reason,
                tools=[call.name for call in calls],
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                cache_creation_input_tokens=response.usage.cache_creation_input_tokens or 0,
                cache_read_input_tokens=response.usage.cache_read_input_tokens or 0,
            ),
        )

        # note: a tool_use stop with no tool block would send the api an empty turn
        if stop_reason == "tool_use" and calls:
            # note: send back every block, the API wants the thinking blocks too
            messages.append({"role": "assistant", "content": response.content})
            results = [run_tool(call) for call in calls]
            check_tool_results(calls, results)
            if on_tools:
                on_tools(calls, results)
            messages.append({"role": "user", "content": results})
            continue

        answer = _final_text(response)
        if stop_reason == "end_turn" and answer:
            return answer
        # note: a refusal or a cut off answer is not a recommendation
        return NeedsHumanReview(reason="incomplete_response", turns=turn, stop_reason=stop_reason)

    return NeedsHumanReview(reason="max_turns", turns=max_turns, stop_reason=stop_reason)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Triage one sample event with the raw loop.")
    parser.add_argument("--shipment", required=True, help="shipment ID, e.g. SH-0003")
    parser.add_argument("--max-turns", type=int, default=8)
    add_reason_option(parser)
    args = parser.parse_args(argv)
    event = next((e for e in load_events().values() if e.shipment_id == args.shipment), None)
    if event is None:
        parser.error(f"no sample event for shipment {args.shipment}")
    if args.max_turns < 1:
        parser.error("--max-turns must be at least 1")
    settings = Settings()
    purpose = Purpose(
        run_name="raw loop",
        run_reason=checked_reason(parser, args.reason, live=settings.llm_mode == "live"),
        case=event.event_id,
    )
    try:
        client = get_client(settings, live_meter(settings, purpose, run_id=uuid.uuid4().hex))
    except ValueError as exc:
        parser.error(str(exc))

    if isinstance(sys.stdout, io.TextIOWrapper):
        # note: windows consoles may not be utf-8 and the model can return any character
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        result = run_agent(event, args.max_turns, client=client)
    except APIError as exc:
        print(f"Model request failed: {exc.message}", file=sys.stderr)
        return 1
    except BudgetExceeded as exc:
        print(f"Live limit reached: {exc}", file=sys.stderr)
        return 1
    print(result if isinstance(result, str) else result.model_dump_json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
