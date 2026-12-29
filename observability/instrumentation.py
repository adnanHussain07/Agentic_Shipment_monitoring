"""The spans of a triage. Nothing here decides anything, it only writes down what happened."""

import json
from collections.abc import Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace import (
    NonRecordingSpan,
    Span,
    SpanContext,
    SpanKind,
    StatusCode,
    TraceFlags,
    set_span_in_context,
)
from opentelemetry.util.types import AttributeValue
from pydantic import BaseModel, JsonValue
from shipdesk_core.redaction import REDACTED, hide_text, known_fields, redact
from shipdesk_core.schemas import ExceptionEvent, ToolError, TriageResult
from shipdesk_core.settings import Settings
from shipdesk_core.tools import DISPATCH
from shipdesk_core.untrusted import open_block

from observability import names
from observability.otel_config import sent_arguments

if TYPE_CHECKING:
    # note: a type only. the MCP server uses this module, and anthropic is slow to load
    from anthropic.types import Message

Capture = Literal["off", "redacted", "full"]
WORKFLOW: Final = "shipment-triage"
_TOOL_NAMES: Final = DISPATCH.keys() | {"notify_customer", "submit_triage_result"}
_tracer = trace.get_tracer("shipdesk")


@contextmanager
def _span(
    name: str,
    attributes: Mapping[str, AttributeValue],
    *,
    kind: SpanKind = SpanKind.INTERNAL,
    context: Context | None = None,
    expected: tuple[type[BaseException], ...] = (),
) -> Iterator[Span]:
    with _tracer.start_as_current_span(
        name,
        context=context,
        kind=kind,
        attributes=dict(attributes),
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except expected:
            raise
        except Exception as exc:
            # note: the type only, the text could hold data
            span.set_attribute(names.ERROR_TYPE, type(exc).__qualname__)
            span.set_status(StatusCode.ERROR)
            raise


def _parent(trace_id: str, span_id: str | None) -> Context:
    # note: a run that started without tracing has no span id, any fixed one will do
    parent = SpanContext(
        trace_id=int(trace_id, 16),
        span_id=int(span_id or trace_id[:16], 16) or 1,
        is_remote=True,
        trace_flags=TraceFlags(TraceFlags.SAMPLED),
    )
    return set_span_in_context(NonRecordingSpan(parent))


@dataclass(frozen=True)
class RunSpan:
    span: Span

    @property
    def ids(self) -> tuple[str, str] | None:
        """Trace and span ID, or nothing if tracing was never switched on."""
        context = self.span.get_span_context()
        if not context.is_valid:
            return None
        return f"{context.trace_id:032x}", f"{context.span_id:016x}"

    def finish(self, status: str, result: TriageResult | None, tainted: bool) -> None:
        self.span.set_attributes({"shipdesk.run.status": status, "shipdesk.run.tainted": tainted})
        if result:
            record_triage(self.span, result)


@contextmanager
def run_span(
    step: Literal["start", "resume", "continue"],
    thread_id: str,
    event: ExceptionEvent,
    settings: Settings,
    *,
    trace_id: str | None = None,
    root_span_id: str | None = None,
) -> Iterator[RunSpan]:
    """The top of a run. A later step hangs below the first one, whichever process it runs in."""
    attributes: dict[str, AttributeValue] = {
        names.OPERATION: "invoke_workflow",
        names.AGENT_NAME: WORKFLOW,
        names.CONVERSATION_ID: thread_id,
        "shipdesk.run.step": step,
        "shipdesk.llm_mode": settings.llm_mode,
        "shipdesk.event.id": event.event_id,
        "shipdesk.event.code": event.event_code,
        "shipdesk.event.occurred_at": event.occurred_at.isoformat(),
        "shipdesk.event.has_notes": bool(event.raw_payload.notes),
        "shipdesk.shipment.id": event.shipment_id,
        "shipdesk.carrier": event.carrier,
    }
    name = f"invoke_workflow {WORKFLOW}" if step == "start" else f"{step} {WORKFLOW}"
    parent = _parent(trace_id, root_span_id) if trace_id else None
    with _span(name, attributes, context=parent) as span:
        yield RunSpan(span)


def agent_span(name: str, agent_id: str, version: str) -> AbstractContextManager[Span]:
    return _span(
        f"invoke_agent {name}",
        {
            names.OPERATION: "invoke_agent",
            names.AGENT_NAME: name,
            names.AGENT_ID: agent_id,
            names.AGENT_VERSION: version,
        },
    )


def step_span(
    name: str, *, expected: tuple[type[BaseException], ...] = ()
) -> AbstractContextManager[Span]:
    """For the nodes without a model: injection gate, approval and executor."""
    return _span(name, {"shipdesk.node": name}, expected=expected)


def record_triage(span: Span, result: TriageResult) -> None:
    # note: typed fields only, reasoning and evidence are in the model's message
    span.set_attributes(
        {
            "shipdesk.triage.exception_type": result.exception_type,
            "shipdesk.triage.is_false_positive": result.is_false_positive,
            "shipdesk.triage.recommended_action": result.recommended_action,
            "shipdesk.triage.confidence": result.confidence,
            "shipdesk.triage.injection_suspected": result.injection_suspected,
            "shipdesk.triage.is_downstream_effect": result.is_downstream_effect,
        }
    )


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _shown_name(tool_name: str) -> str:
    # note: a model can ask for a tool that doesn't exist, and the name is then its own text
    return tool_name if tool_name in _TOOL_NAMES else "unknown_tool"


def _shown_arguments(arguments: object, capture: Capture) -> str | None:
    if capture == "off":
        return None
    raw: JsonValue = json.loads(_json(arguments))
    return _json(raw if capture == "full" else redact(known_fields(raw)))


def _record_arguments(span: Span, arguments: object, capture: Capture) -> None:
    shown = _shown_arguments(arguments, capture)
    if shown is not None:
        span.set_attribute(names.TOOL_ARGUMENTS, shown)


def sending(arguments: object, capture: Capture) -> AbstractContextManager[None]:
    """What our MCP client puts on the wire, to compare with what the server received."""
    return sent_arguments(_shown_arguments(arguments, capture))


def _is_error(result: JsonValue) -> bool:
    return isinstance(result, Mapping) and "error" in result


def _record_result(span: Span, tool_name: str, result: JsonValue, capture: Capture) -> None:
    if capture == "off":
        return
    if capture == "redacted":
        # note: the calendar's note is our own text, every other note comes from a carrier
        own_text = tool_name == "check_customs_calendar" and not _is_error(result)
        result = redact(result if own_text else hide_text(result))
    span.set_attribute(names.TOOL_RESULT, _json(result))


@dataclass(frozen=True)
class ToolSpan:
    span: Span
    name: str
    capture: Capture

    def record(self, outcome: BaseModel) -> None:
        _record_result(self.span, self.name, outcome.model_dump(mode="json"), self.capture)
        if isinstance(outcome, ToolError):
            self.span.set_attribute(names.ERROR_TYPE, outcome.error)
            self.span.set_status(StatusCode.ERROR)

    def reject(self, reason: str, because: list[str]) -> None:
        """The tool answered, but our code didn't accept it. The model never got this result."""
        self.span.set_attribute(names.ERROR_TYPE, reason)
        self.span.set_attribute("shipdesk.tool.rejected_because", because)
        self.span.set_status(StatusCode.ERROR)


@contextmanager
def tool_span(
    tool_name: str, arguments: object, capture: Capture, call_id: str | None = None
) -> Iterator[ToolSpan]:
    if capture != "full":
        tool_name = _shown_name(tool_name)
    attributes: dict[str, AttributeValue] = {
        names.OPERATION: "execute_tool",
        names.TOOL_NAME: tool_name,
        names.TOOL_TYPE: "function",
    }
    if call_id:
        attributes[names.TOOL_CALL_ID] = call_id
    with _span(f"execute_tool {tool_name}", attributes) as span:
        _record_arguments(span, arguments, capture)
        yield ToolSpan(span, tool_name, capture)


def record_served_call(
    tool_name: str, arguments: object, result: JsonValue, capture: Capture
) -> None:
    """Adds what the MCP server received and returned to the span the SDK opened for the call."""
    span = trace.get_current_span()
    if span.is_recording():
        _record_arguments(span, arguments, capture)
        _record_result(span, tool_name, result, capture)


def _part(block: Any) -> dict[str, JsonValue] | None:
    """One content block in the shape of the conventions. Thinking is left out."""
    data = block if isinstance(block, Mapping) else block.model_dump(mode="json")
    if data["type"] == "text":
        return {"type": "text", "content": data["text"]}
    if data["type"] == "tool_use":
        return {
            "type": "tool_call",
            "id": data["id"],
            "name": data["name"],
            "arguments": data["input"],
        }
    if data["type"] == "tool_result":
        try:
            response = json.loads(open_block(data["content"]))
        except (TypeError, ValueError):
            response = data["content"]
        return {"type": "tool_call_response", "id": data["tool_use_id"], "response": response}
    return None


def _safe_part(part: dict[str, JsonValue]) -> JsonValue:
    """For a tainted run: the model has read carrier text, so anything it writes may repeat it."""
    if part["type"] == "tool_call_response":
        response = part["response"]
        return part | {"response": REDACTED if isinstance(response, str) else hide_text(response)}
    if part["type"] == "tool_call":
        return part | {
            "name": _shown_name(str(part["name"])),
            "arguments": known_fields(part["arguments"]),
        }
    return part | {"content": REDACTED}


def _messages(messages: Iterable[Any], capture: Capture, tainted: bool) -> str:
    shown: list[JsonValue] = []
    for message in messages:
        content = message["content"]
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        parts = [part for part in map(_part, blocks) if part]
        safe: list[JsonValue] = list(parts)
        if capture == "redacted":
            safe = [redact(_safe_part(p) if tainted else p) for p in parts]
        entry: dict[str, JsonValue] = {"role": message["role"], "parts": safe}
        if "finish_reason" in message:
            entry["finish_reason"] = message["finish_reason"]
        shown.append(entry)
    return _json(shown)


@dataclass(frozen=True)
class ChatSpan:
    span: Span
    settings: Settings
    tainted: bool

    def record(self, response: "Message") -> None:
        usage = response.usage
        written = usage.cache_creation_input_tokens or 0
        read = usage.cache_read_input_tokens or 0
        self.span.set_attributes(
            {
                names.RESPONSE_ID: response.id,
                names.RESPONSE_MODEL: response.model,
                names.FINISH_REASONS: [response.stop_reason or "unknown"],
                # note: the conventions count cached tokens in, anthropic's number leaves them out
                names.INPUT_TOKENS: usage.input_tokens + written + read,
                names.OUTPUT_TOKENS: usage.output_tokens,
                names.CACHE_READ_TOKENS: read,
                names.CACHE_WRITE_TOKENS: written,
            }
        )
        # note: mock tokens are made up, so they get no price
        if self.settings.llm_mode == "live":
            from shipdesk_core.metering import PRICES, cost_usd

            if response.model in PRICES:
                cost = cost_usd(
                    response.model, usage.input_tokens, usage.output_tokens, written, read
                )
                self.span.set_attribute(names.COST, cost)
        if self.settings.capture_tool_io != "off":
            message = {
                "role": "assistant",
                "content": response.content,
                "finish_reason": response.stop_reason,
            }
            self.span.set_attribute(
                names.OUTPUT_MESSAGES,
                _messages([message], self.settings.capture_tool_io, self.tainted),
            )


@contextmanager
def chat_span(
    settings: Settings, model: str, max_tokens: int, messages: Iterable[Any], *, tainted: bool
) -> Iterator[ChatSpan]:
    attributes: dict[str, AttributeValue] = {
        names.OPERATION: "chat",
        names.PROVIDER: settings.llm_provider,
        names.REQUEST_MODEL: model,
        names.REQUEST_MAX_TOKENS: max_tokens,
        "shipdesk.llm_mode": settings.llm_mode,
    }
    with _span(f"chat {model}", attributes, kind=SpanKind.CLIENT) as span:
        if span.is_recording() and settings.capture_tool_io != "off":
            span.set_attribute(
                names.INPUT_MESSAGES, _messages(messages, settings.capture_tool_io, tainted)
            )
        yield ChatSpan(span, settings, tainted)
