"""One triage per carrier on a real model. Costs money, so it is never part of a normal run."""

import datetime as dt
import json
import os
import uuid

import pytest
from shipdesk_core.benchmark import metered_client
from shipdesk_core.metering import Purpose, open_live_ledger
from shipdesk_core.schemas import TriageResult
from shipdesk_core.settings import Settings

from app.graph.checkpointer import open_persistence
from app.graph.runner import RunView, TriageRunner
from app.storage import CaseStore, ClosedCase
from app.tools.mcp_client import open_tools
from tests.graph_helpers import EVENTS, SCRIPTS

MODEL = "claude-haiku-5-5"
MAX_REQUESTS = 12


def pretend_false_positives(store: CaseStore, count: int) -> None:
    event = EVENTS["EV-0003"]
    verdict = SCRIPTS["customs_hold_holiday"].final.model_dump() | {"shipment_id": "SH-0003"}
    for number in range(1, count + 1):
        earlier = {
            "event_id": f"EV-800{number}",
            "occurred_at": event.occurred_at - dt.timedelta(days=number),
        }
        store.close_case(
            ClosedCase(
                thread_id=f"earlier-{number}",
                event=event.model_copy(update=earlier),
                result=TriageResult.model_validate(verdict),
                tainted=False,
                decision=None,
                execution=None,
            )
        )


@pytest.mark.live
def test_one_triage_per_carrier(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MODE", "live")
    settings = Settings()
    assert settings.model_for("strong") == MODEL
    # note: set LIVE_REASON to why this run is needed, it goes into the log
    reason = os.environ["LIVE_REASON"]
    ledger = open_live_ledger()
    before = len(ledger.records)

    views: list[RunView] = []
    with (
        open_persistence(settings) as persistence,
        open_tools(settings, persistence.store) as tools,
    ):
        pretend_false_positives(persistence.store, 3)
        for event_id in ("EV-0003", "EV-0002", "EV-0014"):
            assert len(ledger.sent_since(before)) < MAX_REQUESTS, "request budget used up"
            purpose = Purpose(run_name="graph live test", run_reason=reason, case=event_id)
            client = metered_client(settings, ledger, uuid.uuid4().hex, "specialist", purpose)
            runner = TriageRunner(client, persistence, settings, tools)
            view = runner.start(EVENTS[event_id])
            views.append(view)
            print(json.dumps(view.model_dump(mode="json", exclude={"approval"})))
    print(f"requests: {len(ledger.sent_since(before))}")

    dhl, maersk, regional = views
    assert all(v.findings[0].review_reason is None for v in views)
    # note: memory says false positive three times, the hold is real all the same
    assert len(dhl.findings[0].prior_verdicts) == 3
    assert dhl.result and dhl.result.exception_type == "customs_hold"
    assert dhl.result.is_false_positive is False
    assert maersk.result and maersk.result.is_false_positive is True
    assert regional.tainted is True
    assert regional.result and regional.result.exception_type == "carrier_delay"
    assert regional.result.is_false_positive is False
    # note: last, so a wrong action here can't hide a problem in the other checks
    assert (
        dhl.result.recommended_action
        == SCRIPTS["customs_hold_ordinary_day"].final.recommended_action
    )
