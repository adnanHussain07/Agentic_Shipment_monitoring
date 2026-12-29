"""Traces: one per run, nothing private in them, and never a reason for a run to fail."""

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from anthropic.types import TextBlock, Usage
from mcp import Client
from opentelemetry import trace
from pydantic import SecretStr
from shipdesk_core.metering import Ledger
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import RawPayload, ShipmentHistory
from shipdesk_core.settings import Settings
from shipdesk_core.tools import ToolOutcome, call_tool

from app.graph.checkpointer import open_persistence
from app.graph.runner import TriageRunner
from app.mcp_server.roles import ROLE_SCOPES, ActionGrant, Caller
from app.mcp_server.server import build_server
from app.tools.gateway import InProcessTools
from app.tools.mcp_client import _stdio, _tracing_env
from evals import record
from evals.run_evals import child_env
from observability import instrumentation, names, otel_config, show_trace
from observability.otel_config import tracing, tracing_is_on
from tests.graph_helpers import (
    EVENTS,
    SCRIPTS,
    ScriptedMessages,
    call,
    client_with,
    lookup,
    open_runner,
    reply,
    submit,
)

SECRET_KEY = "sk-lf-00000000-test-0000-0000-000000000000"
Spans = list[dict[str, Any]]


@dataclass
class Receiver:
    """Stands in for Langfuse on this machine."""

    url: str = ""
    status: int = 200
    delay: float = 0.0
    requests: list[tuple[str, dict[str, str], bytes]] = field(default_factory=list)


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    state = Receiver()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            headers = {k.lower(): v for k, v in self.headers.items()}
            state.requests.append((self.path, headers, body))
            time.sleep(state.delay)
            try:
                self.send_response(state.status)
                self.send_header("Content-Length", "0")
                self.end_headers()
            except OSError:
                pass  # note: the client gave up waiting

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.block_on_close = False
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield state
    server.shutdown()
    server.server_close()


def langfuse(url: str, **changes: Any) -> Settings:
    values = {
        "trace_export": "langfuse",
        "langfuse_host": url,
        "langfuse_project_id": "project-1",
        "langfuse_secret_key": SecretStr(SECRET_KEY),
    }
    return Settings().model_copy(update=values | changes)


def spans(settings: Settings | None = None) -> Spans:
    return show_trace.read_spans((settings or Settings()).trace_jsonl_path)


def named(found: Spans, name: str) -> dict[str, Any]:
    return next(s for s in found if s["name"] == name)


def parent_of(found: Spans, span: dict[str, Any]) -> dict[str, Any]:
    return next(s for s in found if s["context"]["span_id"] == span["parent_id"])


def test_one_trace_from_the_supervisor_to_the_model_and_the_tools() -> None:
    settings = Settings()
    with tracing(settings), open_runner() as (runner, _):
        view = runner.start(EVENTS["EV-0003"], "t1")
    found = spans()
    assert {show_trace.trace_id(s) for s in found} == {view.trace_id}
    root = named(found, "invoke_workflow shipment-triage")
    assert root["parent_id"] is None
    agent = named(found, "invoke_agent dhl_agent")
    for step in ("invoke_agent supervisor", "invoke_agent dhl_agent", "human_approval", "executor"):
        assert parent_of(found, named(found, step)) == root
    chat = named(found, "chat claude-haiku-5-5")
    tool = named(found, "execute_tool check_customs_calendar")
    assert parent_of(found, chat) == parent_of(found, tool) == agent
    assert chat["attributes"][names.PROVIDER] == "anthropic"
    assert chat["attributes"][names.INPUT_TOKENS] > 0
    assert chat["attributes"][names.FINISH_REASONS] == ["tool_use"]
    assert names.COST not in chat["attributes"]
    assert json.loads(tool["attributes"][names.TOOL_ARGUMENTS])["country_code"] == "US"
    assert agent["attributes"][names.AGENT_VERSION]
    # note: the conventions want the name of a workflow here too
    assert root["attributes"][names.AGENT_NAME] == "shipment-triage"
    assert agent["attributes"][names.AGENT_NAME] == "dhl_agent"
    assert agent["attributes"][names.AGENT_ID] == "shipdesk.dhl_agent"
    supervisor = named(found, "invoke_agent supervisor")
    assert supervisor["attributes"][names.AGENT_ID] == "shipdesk.supervisor"
    assert all(s["attributes"][names.CONVERSATION_ID] == "t1" for s in found)


def test_cached_tokens_count_as_input() -> None:
    answer = reply(submit("customs_hold_ordinary_day"))
    answer.usage.cache_read_input_tokens = 30
    answer.usage.cache_creation_input_tokens = 200
    with tracing(Settings()), open_runner(ScriptedMessages(answer)) as (runner, _):
        runner.start(EVENTS["EV-0003"])
    usage = named(spans(), "chat claude-haiku-5-5")["attributes"]
    assert usage[names.INPUT_TOKENS] == 231
    assert (usage[names.CACHE_READ_TOKENS], usage[names.CACHE_WRITE_TOKENS]) == (30, 200)


def test_a_resumed_run_stays_in_its_trace() -> None:
    with tracing(Settings()), open_runner() as (runner, _):
        paused = runner.start(EVENTS["EV-0007"], "t1")
        done = runner.resume("t1", "approved", "Sam Miller")
    found = spans()
    assert done.trace_id == paused.trace_id
    assert {show_trace.trace_id(s) for s in found} == {paused.trace_id}
    approvals = [s for s in found if s["name"] == "human_approval"]
    assert [s["attributes"]["shipdesk.approval.status"] for s in approvals] == [
        "waiting",
        "approved",
    ]
    # note: waiting for a person is not an error, and a name doesn't belong in a trace
    assert {s["status"]["status_code"] for s in found} == {"UNSET"}
    assert "Miller" not in Settings().trace_jsonl_path.read_text(encoding="utf-8")


def test_a_run_from_before_tracing_can_be_resumed_with_it() -> None:
    with open_runner() as (runner, _):
        paused = runner.start(EVENTS["EV-0007"], "t1")
        with tracing(Settings()):
            assert runner.resume("t1", "rejected", "Sam").trace_id == paused.trace_id
    assert {show_trace.trace_id(s) for s in spans()} == {paused.trace_id}


PRIVATE = {
    "customer": "CUST-55501",
    "email": "jane.doe@example.com",
    "phone": "+49 30 1234 5678",
    "bare phone": "5551234567",
    "api key": "sk-ant-api03-AbCdEf123456",
    "langfuse key": SECRET_KEY,
    "jwt": "eyJhbGciOiJFUzI1NiJ9.eyJzdWIiOiJleGVjdXRvciJ9.c2lnbmF0dXJl",
    "bearer": "Bearer abcdef0123456789",
    "database password": "hunter2pass",
}
NOTE_WORDS = "gate jammed behind warehouse"
RAW_NOTE = f"{NOTE_WORDS} {' '.join(PRIVATE.values())}"


class LeakyTools(InProcessTools):
    """Carrier text in every place where it can appear, and an error full of secrets."""

    def lookup(self, name: str, tool_input: object) -> ToolOutcome:
        if name == "check_customs_calendar":
            raise RuntimeError(f"postgresql://agent:hunter2pass@db/x {RAW_NOTE}")
        history = call_tool(name, {"shipment_id": "SH-0003"})
        assert isinstance(history, ShipmentHistory)
        scans = [scan.model_copy(update={"note": RAW_NOTE}) for scan in history.scans]
        return history.model_copy(update={"scans": scans})


async def leaky_run(settings: Settings) -> None:
    event = EVENTS["EV-0003"].model_copy(update={"raw_payload": RawPayload(notes=RAW_NOTE)})
    # note: a model that repeats everything it has read
    replies = ScriptedMessages(
        reply(TextBlock(type="text", text=f"The note says {RAW_NOTE}"), lookup("SH-0003")),
        reply(call("check_customs_calendar", country_code="US", date=RAW_NOTE)),
        reply(submit("customs_hold_ordinary_day", reasoning=RAW_NOTE, evidence=[RAW_NOTE])),
    )
    grant = ActionGrant(run_id="t1", shipment_id="SH-0003")
    caller = Caller(ROLE_SCOPES["client"] | {"notify:write"}, grant, "token")
    payload = event.model_dump(mode="json")
    with tracing(settings), open_persistence(settings) as persistence:
        tools = LeakyTools(persistence)
        TriageRunner(client_with(replies), persistence, settings, tools).start(event)
        async with Client(build_server(settings, lambda: caller)) as client:
            await client.call_tool("ingest_exception_event", {"event": payload})
            message = {"request_id": "t1", "shipment_id": "SH-0003", "message": RAW_NOTE}
            await client.call_tool("notify_customer", message)
            await client.call_tool("get_shipment_history", {"shipment_id": RAW_NOTE})


async def test_nothing_private_leaves_in_a_span(receiver: Receiver) -> None:
    settings = langfuse(receiver.url)
    await leaky_run(settings)
    sent = b"".join(body for _, _, body in receiver.requests).decode("utf-8", "replace")
    written = settings.trace_jsonl_path.read_text(encoding="utf-8")
    for place, text in (("sent", sent), ("file", written)):
        # note: make sure that there was something to leak
        assert "execute_tool get_shipment_history" in text, place
        assert "tools/call ingest_exception_event" in text, place
        for kind, value in (PRIVATE | {"note": NOTE_WORDS}).items():
            assert value not in text, f"{kind} in {place}"
            assert json.dumps(value)[1:-1] not in text, f"{kind} in {place}"
    chats = [s for s in spans(settings) if s["name"].startswith("chat")]
    # note: hidden, but the codes needed for debugging are still there
    assert "[REDACTED]" in chats[-1]["attributes"][names.OUTPUT_MESSAGES]
    assert "escalate_carrier" in chats[-1]["attributes"][names.OUTPUT_MESSAGES]


async def test_the_leak_test_would_see_a_leak() -> None:
    settings = Settings().model_copy(update={"capture_tool_io": "full"})
    await leaky_run(settings)
    text = settings.trace_jsonl_path.read_text(encoding="utf-8")
    assert NOTE_WORDS in text and PRIVATE["email"] in text
    # note: the text of an exception stays out even here
    assert "postgresql://" not in text


def test_no_fixture_run_leaks_a_customer_or_a_carrier_note() -> None:
    from shipdesk_core.fixtures import load_shipments

    with tracing(Settings()), open_runner() as (runner, _):
        for event in EVENTS.values():
            runner.start(event)
    text = Settings().trace_jsonl_path.read_text(encoding="utf-8")
    shipments = load_shipments().values()
    notes = [scan.note for s in shipments for scan in s.scans if scan.note]
    notes += [e.raw_payload.notes for e in EVENTS.values() if e.raw_payload.notes]
    assert notes
    for private in [s.customer_ref for s in shipments] + notes:
        assert private not in text
        assert json.dumps(json.dumps(private))[3:-3] not in text


def test_capture_off_keeps_names_only() -> None:
    settings = Settings().model_copy(update={"capture_tool_io": "off"})
    with tracing(settings), open_runner(settings=settings) as (runner, _):
        runner.start(EVENTS["EV-0003"])
    content = {
        names.TOOL_ARGUMENTS,
        names.TOOL_RESULT,
        names.INPUT_MESSAGES,
        names.OUTPUT_MESSAGES,
    }
    assert not any(content & set(s["attributes"]) for s in spans())


def test_langfuse_gets_the_documented_request(receiver: Receiver) -> None:
    with tracing(langfuse(receiver.url)), open_runner() as (runner, _):
        runner.start(EVENTS["EV-0003"])
    assert receiver.requests
    for path, headers, _ in receiver.requests:
        assert path == "/api/public/otel/v1/traces"
        assert headers["authorization"] == f"Bearer {SECRET_KEY}"
        assert headers["langfuse-project-id"] == "project-1"
        assert headers["x-langfuse-ingestion-version"] == "4"


def test_another_receiver_never_gets_the_langfuse_key(receiver: Receiver) -> None:
    settings = langfuse(
        "https://unused.invalid", trace_export="otlp", otel_exporter_otlp_endpoint=receiver.url
    )
    with tracing(settings), open_runner() as (runner, _):
        runner.start(EVENTS["EV-0003"])
    [(path, headers, _), *_] = receiver.requests
    assert path == "/v1/traces"
    assert "authorization" not in headers and "langfuse-project-id" not in headers


def test_keys_alone_send_nothing(receiver: Receiver, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TRACE_EXPORT")
    assert Settings(_env_file=None).trace_export == "none"  # type: ignore[call-arg]
    settings = langfuse(receiver.url, trace_export="none")
    with tracing(settings), open_runner() as (runner, _):
        runner.start(EVENTS["EV-0003"])
    assert receiver.requests == []


def test_evals_send_nothing_even_when_sending_is_on(receiver: Receiver, tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "calls.jsonl", max_requests=100, max_usd=1.0)
    run = record.run_event(EVENTS["EV-0003"], langfuse(receiver.url), ledger)
    assert run.result
    assert not tracing_is_on()
    assert receiver.requests == []
    assert child_env("live", 1)["TRACE_EXPORT"] == "none"


def test_a_server_we_start_follows_this_process(receiver: Receiver) -> None:
    settings = langfuse(receiver.url)
    assert _tracing_env(settings)["TRACE_EXPORT"] == "none"
    assert SECRET_KEY not in _tracing_env(settings).values()
    with tracing(settings):
        assert _tracing_env(settings)["TRACE_EXPORT"] == "langfuse"
    assert _stdio(settings, None)


def down(receiver: Receiver) -> str:
    # note: port 9 is never a web server
    return "http://127.0.0.1:9"


def slow(receiver: Receiver) -> str:
    receiver.delay = 30
    return receiver.url


def rejected(receiver: Receiver) -> str:
    receiver.status = 401
    return receiver.url


# note: far more than a slow import needs, so only a real hang gets here
HANG_SECONDS = 120
# note: 3.5 s to stop sending here and 1.5 s in the MCP server, plus some room
MAX_ADDED_SECONDS = 7.0


@pytest.mark.parametrize("trouble", [down, slow, rejected])
def test_langfuse_trouble_does_not_hold_up_a_run(
    trouble: Callable[[Receiver], str], receiver: Receiver, tmp_path: Path
) -> None:
    """The same run in this process with and without sending, so the imports don't count."""
    # note: only loaded when something is sent
    import opentelemetry.exporter.otlp.proto.http.trace_exporter  # noqa: F401

    def seconds(settings: Settings, name: str) -> float:
        # note: sqlite, so there is a real MCP server with the same trouble
        store = {"checkpointer_backend": "sqlite", "sqlite_path": tmp_path / name}
        settings = settings.model_copy(update=store)
        started = time.monotonic()
        with tracing(settings), open_runner(settings=settings) as (runner, _):
            assert runner.start(EVENTS["EV-0003"]).status == "finished"
        return time.monotonic() - started

    without = seconds(Settings(), "a.sqlite")
    added = seconds(langfuse(trouble(receiver)), "b.sqlite") - without
    assert added < MAX_ADDED_SECONDS


@pytest.mark.parametrize("trouble", [down, slow, rejected])
def test_langfuse_trouble_is_one_warning(
    trouble: Callable[[Receiver], str], receiver: Receiver, tmp_path: Path
) -> None:
    """The whole command as a user runs it. Its MCP server has the same trouble and stays quiet."""
    env = os.environ | {
        "CHECKPOINTER_BACKEND": "sqlite",
        "TRACE_EXPORT": "langfuse",
        "LANGFUSE_HOST": trouble(receiver),
        "LANGFUSE_PROJECT_ID": "project-1",
        "LANGFUSE_SECRET_KEY": SECRET_KEY,
    }
    done = subprocess.run(
        [sys.executable, "-m", "app.cli", "run", "--shipment", "SH-0003", "--thread", "t1"],
        cwd=repo_root(),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=HANG_SECONDS,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert '"status": "finished"' in done.stdout
    assert '"recommended_action": "escalate_carrier"' in done.stdout
    assert done.stderr.splitlines() == [
        "Starting thread t1",
        "Traces are not reaching 127.0.0.1. The run is not affected.",
    ]
    assert SECRET_KEY not in done.stdout
    # note: the file still has the whole trace, the spans of the server included
    assert named(spans(), "invoke_workflow shipment-triage")
    assert named(spans(), "tools/call get_shipment_history")


def test_a_file_that_cannot_be_written_is_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = Settings().model_copy(update={"trace_jsonl_path": tmp_path})
    with tracing(settings), open_runner() as (runner, _):
        assert runner.start(EVENTS["EV-0003"]).status == "finished"
    assert len(caplog.records) == 1


def test_a_failed_write_loses_one_span_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    write, writes = otel_config.JsonlExporter.export, 0

    def fails_twice(self: otel_config.JsonlExporter, batch: Any) -> Any:
        nonlocal writes
        writes += 1
        if writes in (2, 4):
            raise PermissionError("locked by another program")
        return write(self, batch)

    monkeypatch.setattr(otel_config.JsonlExporter, "export", fails_twice)
    with tracing(Settings()):
        for number in range(6):
            with instrumentation.step_span(f"step {number}"):
                pass
    assert [s["name"] for s in spans()] == ["step 0", "step 2", "step 4", "step 5"]
    assert len(caplog.records) == 1


def test_a_file_that_stays_locked_does_not_hold_up_a_run(tmp_path: Path) -> None:
    path = tmp_path / "locked.jsonl"
    exporter = otel_config.JsonlExporter(path)
    with path.open("ab") as other, otel_config._locked(other):
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            exporter.export([])
        assert time.monotonic() - started < otel_config.LOCK_SECONDS + 1
    exporter.export([])


def test_a_failed_send_pauses_sending_but_not_the_file(receiver: Receiver) -> None:
    receiver.status = 401
    with tracing(langfuse(receiver.url)):
        for number in range(3):
            with instrumentation.step_span(f"step {number}"):
                pass
            # note: longer than the batch delay, so each span would be a request of its own
            time.sleep(2 * otel_config.BATCH_DELAY_MS / 1000)
    assert len(receiver.requests) == 1
    assert [s["name"] for s in spans()] == ["step 0", "step 1", "step 2"]


def both(settings: Settings, receiver: Receiver) -> tuple[tuple[str, str], ...]:
    """What was sent and what is in the file, as text."""
    sent = b"".join(body for _, _, body in receiver.requests).decode("utf-8", "replace")
    return ("sent", sent), ("file", settings.trace_jsonl_path.read_text(encoding="utf-8"))


ONE_WORD = "GATECODE-4711-Mueller"


@pytest.mark.parametrize(
    ("note", "written"),
    [
        (ONE_WORD, ONE_WORD),
        ("gate jammed behind warehouse", "The entrance is blocked close to the depot"),
    ],
    ids=["one word", "paraphrased"],
)
def test_nothing_the_model_writes_on_a_tainted_run_is_shown(
    note: str, written: str, receiver: Receiver, tmp_path: Path
) -> None:
    settings = langfuse(
        receiver.url, checkpointer_backend="sqlite", sqlite_path=tmp_path / "run.sqlite"
    )
    event = EVENTS["EV-0003"].model_copy(update={"raw_payload": RawPayload(notes=note)})
    # note: in every place where a model can put text, real tools and server included
    replies = ScriptedMessages(
        reply(TextBlock(type="text", text=written), lookup("SH-0003")),
        reply(call(written, shipment_id=written)),
        reply(call("get_shipment_history", shipment_id=written)),
        reply(call("get_shipment_history", **{"shipment_id": "SH-0003", written: written})),
        reply(call("check_customs_calendar", country_code=written, date=written)),
        reply(call("check_customs_calendar", country_code="US", date="2026-02-16")),
        reply(submit("customs_hold_ordinary_day", reasoning=written, evidence=[written])),
    )
    with tracing(settings), open_runner(replies, settings) as (runner, _):
        assert runner.start(event).tainted
    for place, text in both(settings, receiver):
        assert "tools/call check_customs_calendar" in text, place
        for secret in {note, written}:
            assert secret not in text, place

    found = spans(settings)
    chat = [s for s in found if s["name"].startswith("chat")][-1]["attributes"]
    [answer] = json.loads(chat[names.OUTPUT_MESSAGES])[0]["parts"]
    shown = answer["arguments"]
    assert (shown["reasoning"], shown["evidence"]) == ("[REDACTED]", "[REDACTED]")
    final = SCRIPTS["customs_hold_ordinary_day"].final
    for name in (
        "shipment_id",
        "exception_type",
        "recommended_action",
        "confidence",
        "is_false_positive",
        "is_downstream_effect",
        "injection_suspected",
    ):
        assert shown[name] == getattr(final, name)
    assert chat[names.INPUT_TOKENS] == chat[names.OUTPUT_TOKENS] == 1
    # note: still visible on every hop, or a wrong country couldn't be found on a tainted run
    for name in ("execute_tool", "MCP send tools/call", "tools/call"):
        calls = [s for s in found if s["name"] == f"{name} check_customs_calendar"]
        assert json.loads(calls[-1]["attributes"][names.TOOL_ARGUMENTS]) == {
            "country_code": "US",
            "date": "2026-02-16",
        }


def test_spans_of_other_libraries_are_cleaned_too(receiver: Receiver) -> None:
    settings = langfuse(receiver.url)
    with (
        tracing(settings),
        pytest.raises(RuntimeError),
        trace.get_tracer("other").start_as_current_span(
            f"GET {PRIVATE['email']}",
            attributes={"url": f"https://x/?key={SECRET_KEY}", "list": [PRIVATE["customer"]]},
        ),
    ):
        raise RuntimeError(NOTE_WORDS)
    [span] = spans(settings)
    [event] = span["events"]
    assert event["attributes"]["exception.type"] == "RuntimeError"
    for place, text in both(settings, receiver):
        assert "https://x/?key=" in text, place
        for value in (PRIVATE["email"], PRIVATE["customer"], SECRET_KEY, NOTE_WORDS):
            assert value not in text, f"{value} in {place}"


def test_a_failed_tool_call_is_an_error_on_its_span() -> None:
    replies = ScriptedMessages(reply(lookup("SH-9999")), reply(submit("customs_hold_ordinary_day")))
    with tracing(Settings()), open_runner(replies) as (runner, _):
        runner.start(EVENTS["EV-0003"])
    span = named(spans(), "execute_tool get_shipment_history")
    assert span["status"]["status_code"] == "ERROR"
    assert span["attributes"][names.ERROR_TYPE] == "shipment_not_found"


def test_the_cost_of_a_live_answer() -> None:
    answer = reply(submit("customs_hold_ordinary_day"))
    answer.model = "claude-haiku-5-5"
    answer.usage = Usage(
        input_tokens=10_000,
        output_tokens=2_000,
        cache_creation_input_tokens=400,
        cache_read_input_tokens=300,
    )
    # note: only the label is live, nothing is requested here
    settings = Settings().model_copy(update={"llm_mode": "live"})
    with (
        tracing(settings),
        instrumentation.chat_span(settings, answer.model, 100, [], tainted=False) as chat,
    ):
        chat.record(answer)
    [span] = spans()
    # note: 0.10, 0.50, 0.125 and 0.01 dollars per million, worked out by hand
    assert span["attributes"][names.COST] == pytest.approx(0.002053)


@pytest.mark.parametrize(
    ("changes", "hint"),
    [
        ({"langfuse_project_id": None}, "LANGFUSE_PROJECT_ID"),
        ({"langfuse_secret_key": None}, "LANGFUSE_SECRET_KEY"),
        ({"langfuse_host": "http://langfuse.example"}, "https"),
        ({"trace_export": "otlp"}, "OTEL_EXPORTER_OTLP_ENDPOINT"),
    ],
)
def test_an_incomplete_setup_is_one_warning(
    changes: dict[str, Any], hint: str, caplog: pytest.LogCaptureFixture
) -> None:
    settings = langfuse("https://unused.invalid", **changes)
    with tracing(settings), open_runner() as (runner, _):
        assert runner.start(EVENTS["EV-0003"]).status == "finished"
    [warning] = caplog.records
    assert hint in warning.getMessage()


def test_full_capture_is_never_sent() -> None:
    with (
        pytest.raises(ValueError, match="CAPTURE_TOOL_IO=full"),
        tracing(langfuse("https://unused.invalid", capture_tool_io="full")),
    ):
        pass


def test_processes_can_share_one_file(tmp_path: Path) -> None:
    code = (
        "import sys; from pathlib import Path\n"
        "from observability.otel_config import JsonlExporter\n"
        "class Span:\n"
        "    def to_json(self, indent=None): return '{\"n\": \"' + 'x' * 20000 + '\"}'\n"
        "for _ in range(100): JsonlExporter(Path(sys.argv[1])).export([Span()])\n"
    )
    path = tmp_path / "shared.jsonl"
    children = [
        subprocess.Popen([sys.executable, "-c", code, str(path)])  # noqa: S603
        for _ in range(3)
    ]
    assert [child.wait(60) for child in children] == [0, 0, 0]
    assert [len(s["n"]) for s in show_trace.read_spans(path)] == [20000] * 300


def test_an_error_leaves_its_type_only() -> None:
    with (
        tracing(Settings()),
        pytest.raises(RuntimeError),
        instrumentation.step_span("executor"),
    ):
        raise RuntimeError(RAW_NOTE)
    [span] = spans()
    assert span["attributes"][names.ERROR_TYPE] == "RuntimeError"
    assert span["status"] == {"status_code": "ERROR"}
    assert span["events"] == []


def test_the_viewer_prints_a_tree(capsys: pytest.CaptureFixture[str]) -> None:
    with tracing(Settings()), open_runner() as (runner, _):
        view = runner.start(EVENTS["EV-0003"])
    path = str(Settings().trace_jsonl_path)
    assert show_trace.main([path]) == 0
    out = capsys.readouterr().out
    assert view.trace_id in out
    assert "\n  invoke_agent dhl_agent" in out and "\n    execute_tool" in out
    assert show_trace.main([path, "0" * 32]) == 1


def test_the_sent_arguments_follow_the_same_rules() -> None:
    def send(capture: instrumentation.Capture) -> dict[str, Any]:
        settings = Settings()
        settings.trace_jsonl_path.unlink(missing_ok=True)
        arguments = {"shipment_id": "SH-0003", "country_code": RAW_NOTE}
        with (
            tracing(settings),
            instrumentation.sending(arguments, capture),
            trace.get_tracer("mcp").start_as_current_span(
                "send", kind=trace.SpanKind.CLIENT, attributes={names.MCP_METHOD: "tools/call"}
            ),
        ):
            pass
        [span] = spans()
        return dict(span["attributes"])

    assert json.loads(send("redacted")[names.TOOL_ARGUMENTS]) == {
        "shipment_id": "SH-0003",
        "country_code": "[REDACTED]",
    }
    assert names.TOOL_ARGUMENTS not in send("off")
