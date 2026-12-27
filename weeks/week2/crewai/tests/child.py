"""Separate processes for the restart, crash and telemetry tests."""

import os
import socket
import sys
import time
from pathlib import Path
from typing import Any

tried: list[str] = []


def block_network() -> None:
    real_connect = socket.socket.connect

    def refuse(host: Any, *_: Any, **__: Any) -> Any:
        tried.append(str(host))
        raise socket.gaierror("blocked by the test")

    def connect(self: socket.socket, address: Any) -> None:
        # note: asyncio on windows talks to itself over loopback
        if address[0] in ("127.0.0.1", "::1"):
            return real_connect(self, address)
        tried.append(str(address))
        raise OSError("blocked by the test")

    socket.getaddrinfo = refuse
    socket.socket.connect = connect  # type: ignore[method-assign, assignment]


def start_and_hang(db: Path) -> None:
    from conftest import Desk
    from flow_version.triage_flow import start_flow
    from shipdesk_core.fixtures import load_events

    desk = Desk(db.parent)
    start_flow(load_events()["EV-0007"], "t1", desk.make, db)
    print("PAUSED", flush=True)
    time.sleep(600)


def resume(db: Path, crash: bool) -> None:
    from flow_version.triage_flow import Decision, TriageFlow, resume_flow

    if crash:
        # note: dies right before the action, like a power cut
        TriageFlow.record_action = lambda _: os._exit(9)  # type: ignore[method-assign, assignment]
    state = resume_flow("t1", Decision(decision="approved", by="Sam"), db)
    print(f"EXECUTED {state.executed}", flush=True)


def telemetry(db: Path, on: bool) -> None:
    block_network()
    import quiet  # noqa: F401

    if on:
        # note: proves that the block would catch it. nothing leaves the machine
        for name in ("CREWAI_DISABLE_TELEMETRY", "CREWAI_DISABLE_TRACKING", "OTEL_SDK_DISABLED"):
            os.environ[name] = "false"
    # note: crewai reads the switches when it is imported, so not before this line
    from conftest import Desk
    from crew_version.crew import run_crew
    from flow_version.triage_flow import start_flow
    from shipdesk_core.fixtures import load_events

    desk = Desk(db.parent)
    run_crew(load_events()["EV-0002"], desk.make)
    start_flow(load_events()["EV-0002"], "t1", desk.make, db)
    from crewai.telemetry import Telemetry

    provider = getattr(Telemetry(), "provider", None)
    if provider is not None:
        provider.force_flush(5000)
    print(f"TRIED {sorted(set(tried))}", flush=True)
    os._exit(0)


if __name__ == "__main__":
    sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
    path = Path(sys.argv[2])
    match sys.argv[1]:
        case "start":
            start_and_hang(path)
        case "resume":
            resume(path, crash=False)
        case "crash":
            resume(path, crash=True)
        case "telemetry-off":
            telemetry(path, on=False)
        case "telemetry-on":
            telemetry(path, on=True)
