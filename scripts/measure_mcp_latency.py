"""How long one tool call takes in process, over stdio and over HTTP. No model is involved."""

import argparse
import socket
import statistics
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Final

import uvicorn
from shipdesk_core.schemas import ShipmentHistory
from shipdesk_core.settings import Settings
from shipdesk_core.tools import ToolOutcome, call_tool

from app.mcp_server.http import http_app
from app.tools.mcp_client import McpTools

TOOL: Final = "get_shipment_history"
ARGUMENTS: Final = {"shipment_id": "SH-0001"}
Lookup = Callable[[str, object], ToolOutcome]


def _seconds(lookup: Lookup) -> float:
    started = time.perf_counter()
    outcome = lookup(TOOL, ARGUMENTS)
    seconds = time.perf_counter() - started
    if not isinstance(outcome, ShipmentHistory):
        raise RuntimeError(f"the call failed: {outcome}")
    return seconds


def measure(name: str, lookup: Lookup, calls: int, warm_up: int) -> None:
    first = _seconds(lookup)
    for _ in range(warm_up):
        _seconds(lookup)
    times = [_seconds(lookup) * 1000 for _ in range(calls)]
    p95 = statistics.quantiles(times, n=20)[-1]
    print(
        f"{name:<10} median {statistics.median(times):6.2f} ms, p95 {p95:6.2f} ms, "
        f"{calls} calls after {warm_up} warm-up calls. First call {first:.2f} s"
    )


@contextmanager
def _http_server(settings: Settings, port: int) -> Iterator[None]:
    config = uvicorn.Config(http_app(settings), port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("the HTTP server did not start")
        time.sleep(0.02)
    try:
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@contextmanager
def _tools(settings: Settings) -> Iterator[McpTools]:
    tools = McpTools(settings)
    try:
        yield tools
    finally:
        tools.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, default=1000)
    parser.add_argument("--warm-up", type=int, default=50)
    args = parser.parse_args(argv)
    if args.calls < 2 or args.warm_up < 0:
        parser.error("needs at least 2 calls, and no negative warm-up")

    measure("in process", call_tool, args.calls, args.warm_up)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory() as folder:
        # note: its own keys and port, so a running server is left alone
        stdio = Settings(
            mcp_transport="stdio",
            mcp_http_url=f"{base}/mcp",
            mcp_auth_issuer=base,
            mcp_auth_dir=Path(folder),
        )
        with _tools(stdio) as tools:
            measure("stdio", tools.lookup, args.calls, args.warm_up)
        http = stdio.model_copy(update={"mcp_transport": "http"})
        with _http_server(http, port), _tools(http) as tools:
            measure("http", tools.lookup, args.calls, args.warm_up)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
