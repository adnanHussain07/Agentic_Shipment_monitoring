"""Log every request with the reason for it, retries included, so no spend goes unexplained."""

import datetime as dt
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

from anthropic import APIRequest, APIResponse, CallNext, Middleware
from anthropic.types import Message, StopReason, ToolUseBlock
from shipdesk_core.metering import PRICES, BudgetExceeded, Purpose
from shipdesk_core.metering import Step as LiveStep
from shipdesk_core.schemas import Contract, ShipmentId

Step = Literal["evidence", "strict", "instructor"]
LIVE_STEPS: dict[Step, LiveStep] = {
    "evidence": "triage turn",
    "strict": "strict answer",
    "instructor": "instructor answer",
}


class CallRecord(Contract):
    """One HTTP request. No message text, so no shipment data ends up in the log."""

    number: int
    sent_at: dt.datetime
    mode: Literal["mock", "live"]
    provider: Literal["anthropic", "openrouter"]
    model: str
    step: Step
    shipment_id: ShipmentId
    run: int
    attempt: int
    why: str
    status: int | None
    request_id: str | None = None
    stop_reason: StopReason | None = None
    called_tool: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    latency_s: float


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float | None:
    if model not in PRICES:
        return None
    price_in, _, _, price_out = PRICES[model]
    return round((input_tokens * price_in + output_tokens * price_out) / 1_000_000, 6)


class CallRecorder(Middleware):
    """Sits inside the client, because instructor and the SDK both retry on their own."""

    def __init__(
        self,
        *,
        mode: Literal["mock", "live"],
        provider: Literal["anthropic", "openrouter"],
        max_requests: int,
        log_path: Path,
    ) -> None:
        self.records: list[CallRecord] = []
        self._mode = mode
        self._provider = provider
        self._max_requests = max_requests
        self._log_path = log_path
        self._context: tuple[Step, str, int, str] | None = None
        self._current: list[CallRecord] = []

    @contextmanager
    def purpose(
        self, step: Step, shipment_id: str, run: int, why: str
    ) -> Iterator[list[CallRecord]]:
        """Every request needs a reason; the yielded list fills up with the ones sent."""
        self._context, self._current = (step, shipment_id, run, why), []
        try:
            yield self._current
        finally:
            self._context = None

    def live_purpose(self, run_reason: str) -> Purpose:
        """The same reason for the project's log of live requests."""
        if self._context is None:
            raise RuntimeError("wrap the request in purpose(), every call needs a reason")
        step, shipment_id, run, why = self._context
        return Purpose(
            run_name="strict vs instructor",
            run_reason=run_reason,
            case=shipment_id,
            round=run,
            step=LIVE_STEPS[step],
            reasons=(self._why(why, step),),
        )

    def _why(self, why: str, step: Step) -> str:
        if not self._current:
            return why
        last = self._current[-1]
        if last.status != 200:
            return f"SDK retry: the previous request failed with {last.status or 'no response'}"
        if step == "evidence":
            return f"{why}: next turn, after the tool results"
        if not last.called_tool:
            return "instructor retry: the previous reply was text, not a tool call"
        return "instructor retry: the previous reply failed validation"

    def handle(self, request: APIRequest, call_next: CallNext) -> APIResponse[Any]:
        if self._context is None:
            raise RuntimeError("wrap the request in purpose(), every call needs a reason")
        if len(self.records) >= self._max_requests:
            raise BudgetExceeded(f"stopped before request {self._max_requests + 1}")
        step, shipment_id, run, why = self._context
        body = request.json
        record = CallRecord(
            number=len(self.records) + 1,
            sent_at=dt.datetime.now(dt.UTC),
            mode=self._mode,
            provider=self._provider,
            model=str(body["model"]) if isinstance(body, dict) else "unknown",
            step=step,
            shipment_id=shipment_id,
            run=run,
            attempt=len(self._current) + 1,
            why=self._why(why, step),
            status=None,
            latency_s=0.0,
        )
        started = time.perf_counter()
        try:
            response = call_next(request)
            record.status = response.status_code
            record.request_id = response.request_id
            reply = response.parse() if response.status_code == 200 else None
            if isinstance(reply, Message):
                record.stop_reason = reply.stop_reason
                record.called_tool = any(isinstance(b, ToolUseBlock) for b in reply.content)
                record.input_tokens = reply.usage.input_tokens
                record.output_tokens = reply.usage.output_tokens
                if self._mode == "live":
                    record.cost_usd = cost_usd(
                        record.model, record.input_tokens, record.output_tokens
                    )
            return response
        finally:
            record.latency_s = round(time.perf_counter() - started, 3)
            self.records.append(record)
            self._current.append(record)
            self._write(record)

    def _write(self, record: CallRecord) -> None:
        # note: written right away, so a crash can't lose a call that was paid for
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        with self._log_path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(record.model_dump_json() + "\n")
