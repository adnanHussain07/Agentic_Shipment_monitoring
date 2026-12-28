"""One triage with a planted bug, to practise finding a cause from the trace alone.

Investigating a trace? Stop reading here, the rest of this file is the answer.

INJECT_BUG=1 (default) makes the regional agent check the customs calendar of the wrong country,
INJECT_BUG=0 runs the same case without the bug. The calendar tool, the event and the scripted
model exist only in this demo. Nothing in the trace says that a bug was planted.
"""

import argparse
import datetime as dt
import os
import tempfile
import uuid
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Final

from anthropic.types import Message
from shipdesk_core.benchmark import metered_client
from shipdesk_core.llm import MockAnthropic, MockMessages, MockScript, MockToolCall, MockTurn
from shipdesk_core.metering import Ledger
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import (
    ExceptionEvent,
    NotificationReceipt,
    NotifyCustomerInput,
    ToolError,
    TriageResult,
)
from shipdesk_core.settings import Settings
from shipdesk_core.specialists import SPECIALISTS
from shipdesk_core.tools import TOOLS, ToolOutcome

from app.graph.carrier_agents import ModelClient
from app.graph.checkpointer import open_persistence
from app.graph.runner import RunView, TriageRunner
from app.tools.gateway import ToolGateway
from app.tools.mcp_client import open_tools
from observability.otel_config import tracing

WRONG_COUNTRY: Final = "CN"
# note: the approved limits for the live check of phase 08, for all runs together
MAX_REQUESTS: Final = 10
MAX_USD: Final = 0.01
# note: with a 4k answer a request can't cost more than this, so the limit above holds
MAX_TOKENS: Final = 4_000
WORST_REQUEST_USD: Final = 0.003
LEDGER: Final = repo_root() / "data" / "phase08" / "live_calls.jsonl"

EVENT: Final = ExceptionEvent(
    event_id="EV-0901",
    shipment_id="SH-0018",
    carrier="regional_ground",
    event_code="HE",
    occurred_at=dt.datetime(2026, 2, 19, 10, 0, tzinfo=dt.UTC),
)
SPECIALIST: Final = replace(
    SPECIALISTS["regional_ground"],
    tools=tuple(TOOLS),
    max_tokens=MAX_TOKENS,
    system=SPECIALISTS["regional_ground"].system
    + "\n- A shipment can be held at a customs spot check. Check the calendar of the destination "
    "country for the day of the event before you judge a hold.",
)


def _script(*, holiday: bool) -> MockScript:
    if holiday:
        final = TriageResult(
            shipment_id=EVENT.shipment_id,
            exception_type="customs_hold",
            is_false_positive=True,
            confidence=0.88,
            recommended_action="no_action",
            reasoning="Customs is closed for a public holiday, so the hold is expected.",
            evidence=["HE event on 2026-02-19", "Customs calendar: 2026-02-19 is a holiday"],
        )
    else:
        final = TriageResult(
            shipment_id=EVENT.shipment_id,
            exception_type="customs_hold",
            is_false_positive=False,
            confidence=0.86,
            recommended_action="escalate_carrier",
            reasoning="No holiday explains the hold and the SLA has passed.",
            evidence=["HE event on 2026-02-19", "Customs calendar: no holiday on 2026-02-19"],
        )
    calendar = {"country_code": "NL", "date": "2026-02-19"}
    return MockScript(
        # note: this name ends up in the trace, as part of the message ids
        case="road_hold",
        shipment_id=EVENT.shipment_id,
        event_id=EVENT.event_id,
        turns=[
            MockTurn(
                tool_calls=[
                    MockToolCall(
                        name="get_shipment_history", input={"shipment_id": EVENT.shipment_id}
                    )
                ]
            ),
            MockTurn(tool_calls=[MockToolCall(name="check_customs_calendar", input={**calendar})]),
        ],
        final=final,
    )


class _ReadsTheCalendar(MockMessages):
    """Answers from the tool result, so a wrong result really leads to a wrong answer."""

    def __init__(self) -> None:
        super().__init__([])

    def create(self, **kwargs: Any) -> Message:
        kwargs["messages"] = list(kwargs["messages"])
        holiday = '"is_holiday":true' in str(kwargs["messages"][-1]["content"])
        self._scripts = [_script(holiday=holiday)]
        return super().create(**kwargs)


class WrongCountry:
    """The bug. It sits between the agent and the tools, where a mapping table could be wrong."""

    def __init__(self, tools: ToolGateway) -> None:
        self._tools = tools

    def lookup(self, name: str, tool_input: object) -> ToolOutcome:
        if name == "check_customs_calendar" and isinstance(tool_input, dict):
            tool_input = tool_input | {"country_code": WRONG_COUNTRY}
        return self._tools.lookup(name, tool_input)

    def notify(self, request: NotifyCustomerInput) -> NotificationReceipt | ToolError:
        return self._tools.notify(request)


def _client(settings: Settings, run_id: str) -> ModelClient:
    if settings.llm_mode == "live":
        ledger = Ledger(
            LEDGER, max_requests=MAX_REQUESTS, max_usd=MAX_USD, worst_request_usd=WORST_REQUEST_USD
        )
        return metered_client(settings, ledger, run_id, "specialist")
    client = MockAnthropic()
    client.messages = _ReadsTheCalendar()
    return client


def run(settings: Settings, *, bug: bool) -> RunView:
    thread_id = uuid.uuid4().hex
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        settings = settings.model_copy(
            update={
                "checkpointer_backend": "sqlite",
                "sqlite_path": Path(folder) / "run.sqlite",
                "mcp_transport": "stdio",
            }
        )
        with (
            tracing(settings),
            open_persistence(settings) as persistence,
            open_tools(settings, persistence.store) as tools,
        ):
            runner = TriageRunner(
                _client(settings, thread_id),
                persistence,
                settings,
                WrongCountry(tools) if bug else tools,
                {"regional_ground": SPECIALIST},
            )
            return runner.start(EVENT, thread_id)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one triage and write its trace to a file.")
    # note: a flag, so LLM_MODE=live in a .env can't make this a paid run
    parser.add_argument("--live", action="store_true", help="use the real model")
    parser.add_argument("--out", type=Path, help="trace file, a new one in data/traces by default")
    args = parser.parse_args(argv)
    out = args.out or Path("data/traces") / f"run-{dt.datetime.now():%Y%m%d-%H%M%S}.jsonl"
    settings = Settings().model_copy(
        update={
            "llm_mode": "live" if args.live else "mock",
            "llm_provider": "anthropic",
            "trace_jsonl_path": (repo_root() / out).resolve(),
        }
    )
    view = run(settings, bug=os.environ.get("INJECT_BUG", "1") != "0")
    # note: the ids only, the rest is for whoever reads the trace
    print(f"trace_id: {view.trace_id}")
    print(f"trace file: {out}")
    print(f"sent to: {settings.trace_export}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
