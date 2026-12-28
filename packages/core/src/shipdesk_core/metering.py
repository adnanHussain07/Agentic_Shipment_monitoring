"""Counts every live request and stops before a limit, whichever framework sends it."""

import datetime as dt
import threading
import time
from pathlib import Path
from typing import Any, Final, Literal

from anthropic import APIRequest, APIResponse, CallNext, Middleware
from anthropic.types import Message, ToolUseBlock
from pydantic import Field

from shipdesk_core.schemas import Contract

# note: dollars per million tokens (in, cache write, cache read, out), from PROGRESS.md
PRICES: Final = {"claude-haiku-5-5": (0.10, 0.125, 0.01, 0.50)}
# note: a full 16k answer on a 5k prompt. kept free, so the last request can't cross the limit
WORST_REQUEST_USD: Final = 0.0085


class BudgetExceeded(RuntimeError):
    """Raised before the request leaves."""


class CallRecord(Contract):
    """One HTTP request. No message text, so no shipment data ends up in the log."""

    number: int
    sent_at: dt.datetime
    mode: Literal["mock", "live"]
    provider: Literal["anthropic", "openrouter"]
    model: str
    run_id: str
    role: str
    status: int | None = None
    stop_reason: str | None = None
    tools_called: list[str] = Field(default_factory=list)
    thinking_returned: bool = False
    thinking_sent_back: bool = False
    input_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_s: float = 0.0


def cost_usd(
    model: str, input_tokens: int, output_tokens: int, cache_write: int = 0, cache_read: int = 0
) -> float:
    price_in, price_write, price_read, price_out = PRICES[model]
    total = (
        input_tokens * price_in
        + cache_write * price_write
        + cache_read * price_read
        + output_tokens * price_out
    )
    return round(total / 1_000_000, 6)


class Ledger:
    """One file for all versions, so the limit holds across processes that run in turn."""

    def __init__(
        self,
        path: Path,
        *,
        max_requests: int,
        max_usd: float,
        worst_request_usd: float = WORST_REQUEST_USD,
    ) -> None:
        self._path = path
        self._max_requests = max_requests
        self._max_usd = max_usd
        self._worst_usd = worst_request_usd
        self._lock = threading.Lock()
        self._started = 0
        self.records: list[CallRecord] = []
        if path.exists():
            lines = path.read_text(encoding="utf-8").splitlines()
            self.records = [CallRecord.model_validate_json(line) for line in lines]
            self._started = len(self.records)

    @property
    def spent_usd(self) -> float:
        return round(sum(r.cost_usd for r in self.records), 6)

    def reserve(self) -> int:
        with self._lock:
            if self._started >= self._max_requests:
                raise BudgetExceeded(f"stopped before request {self._max_requests + 1}")
            if self.spent_usd + self._worst_usd > self._max_usd:
                raise BudgetExceeded(f"stopped at ${self.spent_usd}, the limit is ${self._max_usd}")
            self._started += 1
            return self._started

    def add(self, record: CallRecord) -> None:
        with self._lock:
            self.records.append(record)
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # note: written right away, so a crash can't lose a call that was paid for
            with self._path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(record.model_dump_json() + "\n")


def _has_thinking(messages: object) -> bool:
    return isinstance(messages, list) and any(
        isinstance(block, dict) and block.get("type") in ("thinking", "redacted_thinking")
        for message in messages
        if isinstance(message.get("content"), list)
        for block in message["content"]
    )


class Meter(Middleware):
    """Sits inside the client, so a framework can't send a request past it."""

    def __init__(
        self,
        ledger: Ledger,
        *,
        mode: Literal["mock", "live"],
        run_id: str,
        role: str,
        provider: Literal["anthropic", "openrouter"] = "anthropic",
    ) -> None:
        self._ledger = ledger
        self._mode = mode
        self._provider = provider
        self._run_id = run_id
        self._role = role

    def handle(self, request: APIRequest, call_next: CallNext) -> APIResponse[Any]:
        number = self._ledger.reserve()
        body = request.json if isinstance(request.json, dict) else {}
        record = CallRecord(
            number=number,
            sent_at=dt.datetime.now(dt.UTC),
            mode=self._mode,
            provider=self._provider,
            model=str(body.get("model")),
            run_id=self._run_id,
            role=self._role,
            thinking_sent_back=_has_thinking(body.get("messages")),
        )
        started = time.perf_counter()
        try:
            response = call_next(request)
            record.status = response.status_code
            reply = response.parse() if response.status_code == 200 else None
            if isinstance(reply, Message):
                usage = reply.usage
                record.stop_reason = reply.stop_reason
                record.tools_called = [b.name for b in reply.content if isinstance(b, ToolUseBlock)]
                record.thinking_returned = any(
                    b.type in ("thinking", "redacted_thinking") for b in reply.content
                )
                record.input_tokens = usage.input_tokens
                record.output_tokens = usage.output_tokens
                record.cache_write_tokens = usage.cache_creation_input_tokens or 0
                record.cache_read_tokens = usage.cache_read_input_tokens or 0
                if self._mode == "live":
                    record.cost_usd = cost_usd(
                        record.model,
                        record.input_tokens,
                        record.output_tokens,
                        record.cache_write_tokens,
                        record.cache_read_tokens,
                    )
            return response
        finally:
            record.latency_s = round(time.perf_counter() - started, 3)
            self._ledger.add(record)
