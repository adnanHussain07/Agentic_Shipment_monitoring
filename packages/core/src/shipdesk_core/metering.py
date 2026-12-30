"""Logs every live request, and stops the ones without a reason or over the limit."""

import argparse
import datetime as dt
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from anthropic import APIRequest, APIResponse, AsyncAPIResponse, AsyncCallNext, CallNext, Middleware
from anthropic.types import Message, ToolUseBlock
from pydantic import AfterValidator, Field, ValidationError

from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import Contract
from shipdesk_core.settings import Settings

# note: dollars per million tokens (in, cache write, cache read, out), from PROGRESS.md
PRICES: Final = {"claude-haiku-5-5": (0.10, 0.125, 0.01, 0.50)}
# note: a full 16k answer on a 5k prompt. kept free, so the last request can't cross the limit
WORST_REQUEST_USD: Final = 0.0085

Login = Literal["api_key", "subscription"]
Step = Literal[
    "triage turn",
    "manager",
    "strict answer",
    "instructor answer",
    "judge",
    "red-team attack",
    "grader",
    "permission check",
    "cache pre-warm",
]


class Part(Contract):
    """A limit of its own for one kind of run, inside the limit of the phase."""

    max_requests: int
    max_usd: float


class Budget(Contract):
    phase: str
    max_requests: int
    max_usd: float
    subscription_requests: int
    # note: by run name. every request of such a run counts, whoever makes it
    parts: dict[str, Part] = Field(default_factory=dict)


RED_TEAM: Final = "redteam"


# note: what was approved for the current phase, for all its live runs together
LIVE_BUDGET: Final = Budget(
    phase="10",
    max_requests=200,
    max_usd=0.30,
    subscription_requests=0,
    # note: no live red team was approved for this phase
    parts={RED_TEAM: Part(max_requests=0, max_usd=0)},
)
# note: one committed file for the whole project, docs/LIVE_CALLS.md is made from it
LIVE_LOG: Path = repo_root() / "docs" / "live_calls" / "calls.jsonl"

MOCK_REASON: Final = "Mock run, nothing leaves this machine."
TRIAGE_REASONS: Final = (
    "The model gets the event and has to choose its first lookup.",
    "The API keeps no state, so the model needs the lookup results sent back to go on "
    "to the next lookup or its verdict.",
)
MANAGER_REASONS: Final = (
    "The Crew's manager has to hand the event to a specialist.",
    "The Crew's manager has to read the specialist's answer and pass it on.",
)
JUDGE_REASONS: Final = (
    "The judge has to write down what the run achieved before it can score it.",
    "The judge has to compare that outcome with the task to give the score.",
)


class BudgetExceeded(RuntimeError):
    """Raised before the request leaves."""


class MissingReason(ValueError):
    """Raised before the request leaves."""


def _specific(text: str) -> str:
    if len(text.split()) < 5:
        raise ValueError("a live request needs a reason, one specific sentence")
    return text.strip()


Reason = Annotated[str, AfterValidator(_specific)]


class Purpose(Contract):
    """Why a run and its requests are needed. Without one there is no live client."""

    run_name: str = Field(min_length=1)
    run_reason: Reason
    case: str = Field(min_length=1)
    round: int | None = None
    step: Step = "triage turn"
    # note: one per request in order, the last one is for all that follow
    reasons: tuple[Reason, ...] = Field(default=TRIAGE_REASONS, min_length=1)


def add_reason_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reason", help="needed for a live run: why it is necessary, one sentence")


def checked_reason(parser: argparse.ArgumentParser, reason: str | None, *, live: bool) -> str:
    if not live:
        return MOCK_REASON
    try:
        return _specific(reason or "")
    except ValueError as exc:
        parser.error(f"--reason: {exc}")


class SessionTotal(Contract):
    """The Agent SDK only reports tokens for the whole session, not per request."""

    requests: int
    input_tokens: int
    cache_write_tokens: int
    cache_read_tokens: int
    output_tokens: int
    cost_usd: float


class CallRecord(Contract):
    """One HTTP request. No message text, so no shipment data ends up in the log."""

    # note: a refused request was never sent, so it has no number
    number: int | None
    sent_at: dt.datetime
    mode: Literal["mock", "live"]
    provider: Literal["anthropic", "openrouter"]
    model: str
    run_id: str
    role: str
    # note: none in the logs from before phase 09
    phase: str | None = None
    run_name: str | None = None
    run_reason: str | None = None
    case: str | None = None
    round: int | None = None
    step: Step | None = None
    turn: int | None = None
    login: Login | None = None
    result: Literal["ok", "failed", "refused"] | None = None
    reason: str | None = None
    status: int | None = None
    stop_reason: str | None = None
    tools_called: list[str] = Field(default_factory=list)
    thinking_returned: bool = False
    thinking_sent_back: bool = False
    tokens_recorded: bool = True
    input_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    # note: on the last request of an sdk session, for all of its requests
    session: SessionTotal | None = None
    # note: this phase and this login so far, with this request
    phase_usd: float | None = None
    latency_s: float = 0.0


def has_price(model: str) -> bool:
    return model in PRICES or model.endswith(":free")


def cost_usd(
    model: str, input_tokens: int, output_tokens: int, cache_write: int = 0, cache_read: int = 0
) -> float:
    if model.endswith(":free"):
        return 0.0
    price_in, price_write, price_read, price_out = PRICES[model]
    total = (
        input_tokens * price_in
        + cache_write * price_write
        + cache_read * price_read
        + output_tokens * price_out
    )
    return round(total / 1_000_000, 6)


class Ledger:
    """The log and the limit in one, so a request can't have one without the other."""

    def __init__(
        self,
        path: Path,
        *,
        max_requests: int,
        max_usd: float,
        worst_request_usd: float = WORST_REQUEST_USD,
        phase: str | None = None,
        login: Login = "api_key",
        parts: Mapping[str, Part] | None = None,
    ) -> None:
        self.login = login
        self._parts = parts or {}
        # note: requests that were sent and have no answer yet, by run name
        self._open: Counter[str | None] = Counter()
        self._path = path
        self._max_requests = max_requests
        self._max_usd = max_usd
        self._worst_usd = worst_request_usd
        self._phase = phase
        self._lock = threading.Lock()
        self.records: list[CallRecord] = []
        if path.exists():
            lines = path.read_text(encoding="utf-8").splitlines()
            self.records = [CallRecord.model_validate_json(line) for line in lines]
        self._started = len(self._counted)

    @property
    def _counted(self) -> list[CallRecord]:
        # note: records from before phase 09 have no login, all of them used the key
        return [
            r
            for r in self.records
            if r.result != "refused"
            and (self._phase is None or r.phase == self._phase)
            and (r.login or "api_key") == self.login
        ]

    @property
    def requests(self) -> int:
        return len(self._counted)

    @property
    def spent_usd(self) -> float:
        return round(sum(r.session.cost_usd if r.session else r.cost_usd for r in self._counted), 6)

    def sent_since(self, start: int) -> list[CallRecord]:
        return [r for r in self.records[start:] if r.result != "refused"]

    def _check(self, run_name: str | None = None) -> None:
        # note: requests can be under way at the same time, each may still cost the most
        worst = self._worst_usd * (self._open.total() + 1)
        if self._started >= self._max_requests:
            raise BudgetExceeded(f"stopped before request {self._max_requests + 1}")
        if self.spent_usd + worst > self._max_usd:
            raise BudgetExceeded(f"stopped at ${self.spent_usd}, the limit is ${self._max_usd}")
        part = self._parts.get(run_name or "")
        if part is None:
            return
        done, under_way = [r for r in self._counted if r.run_name == run_name], self._open[run_name]
        spent = round(sum(r.cost_usd for r in done), 6)
        if len(done) + under_way >= part.max_requests:
            raise BudgetExceeded(f"{run_name} stopped before request {part.max_requests + 1}")
        if spent + self._worst_usd * (under_way + 1) > part.max_usd:
            raise BudgetExceeded(f"{run_name} stopped at ${spent}, its limit is ${part.max_usd}")

    def reserve(self, run_name: str | None = None) -> int:
        with self._lock:
            self._check(run_name)
            self._started += 1
            self._open[run_name] += 1
            return self._started

    def room(self, wanted: int) -> int:
        """How many requests an SDK session may make, it can't be stopped from inside."""
        with self._lock:
            self._check()
            left = self._max_requests - self._started
            if self._max_usd != float("inf"):
                left = min(left, int((self._max_usd - self.spent_usd) / self._worst_usd))
            return min(wanted, left)

    def add(self, record: CallRecord, *, reserved: bool = True) -> None:
        with self._lock:
            if not reserved:
                self._started += 1
                record.number = self._started
            elif record.result != "refused" and self._open[record.run_name]:
                self._open[record.run_name] -= 1
            self.records.append(record)
            record.phase_usd = self.spent_usd
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # note: written right away, so a crash can't lose a call that was paid for
            with self._path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(record.model_dump_json() + "\n")


def open_live_ledger(login: Login = "api_key") -> Ledger:
    """The only log for live requests. Every live client writes to it."""
    subscription = login == "subscription"
    return Ledger(
        LIVE_LOG,
        max_requests=LIVE_BUDGET.subscription_requests
        if subscription
        else LIVE_BUDGET.max_requests,
        # note: a subscription run costs no credit, so only its requests are limited
        max_usd=float("inf") if subscription else LIVE_BUDGET.max_usd,
        phase=LIVE_BUDGET.phase,
        login=login,
        parts=LIVE_BUDGET.parts,
    )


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
        # note: a function when one client sends requests for several cases
        purpose: Purpose | Callable[[], Purpose],
        provider: Literal["anthropic", "openrouter"] = "anthropic",
    ) -> None:
        self._ledger = ledger
        self._mode = mode
        self._provider = provider
        self._run_id = run_id
        self._role = role
        self._purpose = purpose
        self._answered = 0
        self._last: CallRecord | None = None

    def _reason(self, purpose: Purpose) -> str:
        if self._last and self._last.result == "failed":
            return f"Retry, the previous request failed with {self._last.status or 'no response'}."
        return purpose.reasons[min(self._answered, len(purpose.reasons) - 1)]

    def _open(self, request: APIRequest) -> CallRecord:
        """Everything that can stop a request happens here, before it is sent."""
        try:
            purpose = self._purpose if isinstance(self._purpose, Purpose) else self._purpose()
        except ValidationError as exc:
            raise MissingReason("a live request needs a reason, one specific sentence") from exc
        body = request.json if isinstance(request.json, dict) else {}
        model = str(body.get("model"))
        if self._mode == "live":
            if purpose.run_reason == MOCK_REASON:
                raise MissingReason("a live run needs its own reason, not the one for mock runs")
            if not has_price(model):
                raise ValueError(f"no price for {model}, so the dollar limit can't be checked")
            if body.get("stream"):
                raise ValueError("a streamed reply can't be metered yet")
        record = CallRecord(
            number=None,
            sent_at=dt.datetime.now(dt.UTC),
            mode=self._mode,
            provider=self._provider,
            model=model,
            run_id=self._run_id,
            role=self._role,
            phase=LIVE_BUDGET.phase,
            run_name=purpose.run_name,
            run_reason=purpose.run_reason,
            case=purpose.case,
            round=purpose.round,
            step=purpose.step,
            turn=self._answered + 1,
            login=self._ledger.login,
            reason=self._reason(purpose),
            thinking_sent_back=_has_thinking(body.get("messages")),
        )
        try:
            record.number = self._ledger.reserve(record.run_name)
        except BudgetExceeded:
            record.result = "refused"
            self._ledger.add(record)
            raise
        return record

    def _read(self, record: CallRecord, reply: object) -> None:
        if not isinstance(reply, Message):
            return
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

    def _close(self, record: CallRecord, started: float) -> None:
        record.latency_s = round(time.perf_counter() - started, 3)
        record.result = "ok" if record.status == 200 else "failed"
        self._answered += record.result == "ok"
        self._last = record
        self._ledger.add(record)

    def handle(self, request: APIRequest, call_next: CallNext) -> APIResponse[Any]:
        record = self._open(request)
        started = time.perf_counter()
        try:
            response = call_next(request)
            record.status = response.status_code
            if response.status_code == 200:
                self._read(record, response.parse())
            return response
        finally:
            self._close(record, started)

    async def handle_async(
        self, request: APIRequest, call_next: AsyncCallNext
    ) -> AsyncAPIResponse[Any]:
        record = self._open(request)
        started = time.perf_counter()
        try:
            response = await call_next(request)
            record.status = response.status_code
            if response.status_code == 200:
                self._read(record, await response.parse())
            return response
        finally:
            self._close(record, started)


def live_meter(
    settings: Settings,
    purpose: Purpose,
    *,
    run_id: str,
    role: str = "specialist",
    ledger: Ledger | None = None,
) -> Meter | None:
    """In mock mode there is nothing to log. Runs side by side share a ledger, and its limit."""
    if settings.llm_mode == "mock":
        return None
    return Meter(
        ledger or open_live_ledger(),
        mode="live",
        provider=settings.llm_provider,
        run_id=run_id,
        role=role,
        purpose=purpose,
    )


class SessionMeter:
    """The Agent SDK's CLI sends its own requests, so they are counted by their replies."""

    def __init__(self, ledger: Ledger, *, model: str, run_id: str, purpose: Purpose) -> None:
        if purpose.run_reason == MOCK_REASON:
            raise MissingReason("a live run needs its own reason, not the one for mock runs")
        self._ledger = ledger
        self._model = model
        self._run_id = run_id
        self._purpose = purpose
        self._replies: dict[str | None, CallRecord] = {}

    def _record(self, result: Literal["ok", "failed", "refused"]) -> CallRecord:
        reasons, turn = self._purpose.reasons, len(self._replies)
        return CallRecord(
            number=None,
            sent_at=dt.datetime.now(dt.UTC),
            mode="live",
            provider="anthropic",
            model=self._model,
            run_id=self._run_id,
            role="specialist",
            phase=LIVE_BUDGET.phase,
            **self._purpose.model_dump(exclude={"reasons"}),
            turn=turn + 1,
            login=self._ledger.login,
            result=result,
            reason=reasons[min(turn, len(reasons) - 1)],
            tokens_recorded=False,
        )

    def room(self, wanted: int) -> int:
        try:
            return self._ledger.room(wanted)
        except BudgetExceeded:
            self._ledger.add(self._record("refused"))
            raise

    def on_reply(self, message_id: str | None, *, failed: bool = False) -> None:
        # note: one reply comes in several messages with the same id
        if message_id not in self._replies:
            self._replies[message_id] = self._record("failed" if failed else "ok")

    def close(self, total: SessionTotal | None = None, status: int | None = None) -> None:
        """Called once, also after an error, so replies that were paid for are never lost."""
        if status is not None and status != 200 and not self._replies:
            self.on_reply(None, failed=True)
        records = list(self._replies.values())
        if records:
            records[-1].session = total
            records[-1].status = status
        for record in records:
            self._ledger.add(record, reserved=False)
