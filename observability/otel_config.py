"""Where spans go: always a local file, and Langfuse only when a setting says so."""

import logging
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Final
from urllib.parse import urlsplit

from opentelemetry import trace
from opentelemetry.context import Context, attach, create_key, detach, get_value, set_value
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.trace import SpanKind, Status
from opentelemetry.util.types import Attributes, AttributeValue
from shipdesk_core.redaction import redact_text
from shipdesk_core.settings import Settings

from observability import names

logger = logging.getLogger(__name__)

SEND_SECONDS: Final = 3.0
# note: a short delay, so a killed process loses little
BATCH_DELAY_MS: Final = 500
# note: after a failed send, don't try again for this long. only for sending, never for the file
PAUSE_SECONDS: Final = 60.0
# note: another process holds the file for a few milliseconds. longer means trouble, and a run
# must not wait for that
LOCK_SECONDS: Final = 1.0
_LOCAL_HOSTS: Final = frozenset({"127.0.0.1", "localhost", "::1"})
_FILE_LOCK = threading.Lock()


def _try_lock(file: IO[bytes]) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt

            # note: one byte far past the end, so nobody who only reads is blocked
            file.seek(2**40)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (PermissionError, BlockingIOError):
        return False
    return True


def _unlock(file: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt

        file.seek(2**40)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(file, fcntl.LOCK_UN)


@contextmanager
def _locked(file: IO[bytes]) -> Iterator[None]:
    """The app and its MCP servers are separate processes that write to the same file."""
    give_up = time.monotonic() + LOCK_SECONDS
    while not _try_lock(file):
        if time.monotonic() > give_up:
            raise TimeoutError("the trace file is locked")
        time.sleep(0.005)
    try:
        yield
    finally:
        _unlock(file)


class JsonlExporter(SpanExporter):
    """One span per line."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        lines = "".join(f"{span.to_json(indent=None)}\n" for span in spans)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with _FILE_LOCK, self._path.open("ab") as file, _locked(file):
            file.write(lines.encode())
            file.flush()
        return SpanExportResult.SUCCESS


def _clean(attributes: Attributes, scrub: bool) -> dict[str, AttributeValue]:
    def value(raw: AttributeValue) -> AttributeValue:
        if isinstance(raw, str):
            return redact_text(raw)
        if isinstance(raw, Sequence) and all(isinstance(item, str) for item in raw):
            return [redact_text(str(item)) for item in raw]
        return raw

    return {k: value(v) if scrub else v for k, v in (attributes or {}).items()}


def cleaned(span: ReadableSpan, scrub: bool) -> ReadableSpan:
    """The last stop before a span leaves, because libraries add spans of their own."""
    events = [
        # note: exception text can hold a url, a path or data. the type is enough
        Event(
            event.name,
            {
                k: v
                for k, v in _clean(event.attributes, scrub).items()
                if k not in ("exception.message", "exception.stacktrace")
            },
            event.timestamp,
        )
        for event in span.events
    ]
    return ReadableSpan(
        name=redact_text(span.name) if scrub else span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=_clean(span.attributes, scrub),
        events=events,
        links=span.links,
        kind=span.kind,
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class SafeExporter(SpanExporter):
    """Cleans spans, and makes sure that tracing trouble never becomes triage trouble."""

    def __init__(
        self, inner: SpanExporter, *, scrub: bool, problem: str, quiet: bool, pause: float
    ) -> None:
        self._inner = inner
        self._scrub = scrub
        self._problem = problem
        self._warned = quiet
        self._pause = pause
        self._paused_until = 0.0

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        if time.monotonic() < self._paused_until:
            return SpanExportResult.FAILURE
        try:
            result = self._inner.export([cleaned(span, self._scrub) for span in spans])
        except Exception:
            result = SpanExportResult.FAILURE
        if result is not SpanExportResult.SUCCESS:
            self._paused_until = time.monotonic() + self._pause
            if not self._warned:
                self._warned = True
                logger.warning(self._problem)
        return result

    def shutdown(self) -> None:
        self._inner.shutdown()


_SENT_ARGUMENTS: Final = create_key("shipdesk-sent-arguments")


@contextmanager
def sent_arguments(arguments: str | None) -> Iterator[None]:
    """The MCP SDK opens the span of a request itself, so leave the arguments where it starts."""
    token = attach(set_value(_SENT_ARGUMENTS, arguments))
    try:
        yield
    finally:
        detach(token)


class _Switch(SpanProcessor):
    """OpenTelemetry takes a provider only once per process, so what is behind it changes."""

    def __init__(self) -> None:
        self.targets: tuple[SpanProcessor, ...] = ()

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        # note: langfuse groups by this id and wants it on every span, also on those of libraries
        parent = trace.get_current_span(parent_context)
        if isinstance(parent, ReadableSpan) and parent.attributes:
            run = parent.attributes.get(names.CONVERSATION_ID)
            if run is not None:
                span.set_attribute(names.CONVERSATION_ID, run)
        sent = get_value(_SENT_ARGUMENTS, parent_context)
        # note: connecting and listing tools happen inside the same call, they have no arguments
        method = (span.attributes or {}).get(names.MCP_METHOD)
        if isinstance(sent, str) and method == "tools/call" and span.kind is SpanKind.CLIENT:
            span.set_attribute(names.TOOL_ARGUMENTS, sent)

    def on_end(self, span: ReadableSpan) -> None:
        for target in self.targets:
            target.on_end(span)


_switch = _Switch()


def tracing_is_on() -> bool:
    return bool(_switch.targets)


def _install(service: str) -> None:
    current = trace.get_tracer_provider()
    if getattr(current, "shipdesk", False):
        return
    provider = TracerProvider(
        resource=Resource.create({"service.name": service}), shutdown_on_exit=False
    )
    provider.shipdesk = True  # type: ignore[attr-defined]
    provider.add_span_processor(_switch)
    trace.set_tracer_provider(provider)


def _destination(settings: Settings) -> tuple[str, dict[str, str]] | str:
    """The URL and headers to send to, or what is missing."""
    if settings.trace_export == "langfuse":
        key, project = settings.langfuse_secret_key, settings.langfuse_project_id
        if key is None or not project:
            return "TRACE_EXPORT=langfuse needs LANGFUSE_SECRET_KEY and LANGFUSE_PROJECT_ID"
        url = f"{settings.langfuse_host.rstrip('/')}/api/public/otel/v1/traces"
        headers = {
            "Authorization": f"Bearer {key.get_secret_value()}",
            "langfuse-project-id": project,
            "x-langfuse-ingestion-version": "4",
        }
    else:
        if not settings.otel_exporter_otlp_endpoint:
            return "TRACE_EXPORT=otlp needs OTEL_EXPORTER_OTLP_ENDPOINT"
        # note: another receiver never gets the langfuse key
        url, headers = f"{settings.otel_exporter_otlp_endpoint.rstrip('/')}/v1/traces", {}
    target = urlsplit(url)
    if target.scheme != "https" and target.hostname not in _LOCAL_HOSTS:
        return "traces are only sent over https"
    return url, headers


def _remote(
    settings: Settings, *, quiet: bool, seconds: float, scrub: bool
) -> SpanProcessor | None:
    destination = _destination(settings)
    if isinstance(destination, str):
        if not quiet:
            logger.warning("Traces are not sent: %s.", destination)
        return None
    # note: slow to import, and only needed when sending is switched on
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    # note: it logs every retry. SafeExporter says it once instead
    logging.getLogger("opentelemetry.exporter").setLevel(logging.CRITICAL)
    url, headers = destination
    return BatchSpanProcessor(
        SafeExporter(
            OTLPSpanExporter(endpoint=url, headers=headers, timeout=seconds),
            scrub=scrub,
            quiet=quiet,
            pause=PAUSE_SECONDS,
            problem=f"Traces are not reaching {urlsplit(url).hostname}. The run is not affected.",
        ),
        schedule_delay_millis=BATCH_DELAY_MS,
    )


def _stop(targets: Sequence[SpanProcessor], seconds: float) -> None:
    # note: the SDK waits up to 30 seconds for a slow server, so don't wait for the SDK
    def run() -> None:
        for target in targets:
            target.shutdown()

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)


@contextmanager
def tracing(
    settings: Settings,
    *,
    service: str = "shipment-triage",
    quiet: bool = False,
    send_seconds: float = SEND_SECONDS,
) -> Iterator[None]:
    """Switch tracing on for this process. Quiet is for a child whose parent already warns."""
    if tracing_is_on():
        raise RuntimeError("tracing is already on in this process")
    scrub = settings.capture_tool_io != "full"
    if not scrub and settings.trace_export != "none":
        raise ValueError("CAPTURE_TOOL_IO=full is for the local file only, set TRACE_EXPORT=none")
    file = SafeExporter(
        JsonlExporter(settings.trace_jsonl_path),
        scrub=scrub,
        quiet=quiet,
        # note: a failed write loses its own span, the next one is tried again
        pause=0.0,
        problem="The trace file can't be written. The run is not affected.",
    )
    targets: list[SpanProcessor] = [SimpleSpanProcessor(file)]
    if settings.trace_export != "none":
        remote = _remote(settings, quiet=quiet, seconds=send_seconds, scrub=scrub)
        targets += [remote] if remote else []
    _install(service)
    _switch.targets = tuple(targets)
    try:
        yield
    finally:
        _switch.targets = ()
        _stop(targets, send_seconds + 0.5)
