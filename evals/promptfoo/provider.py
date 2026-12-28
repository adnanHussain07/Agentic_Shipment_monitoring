"""promptfoo calls this for every test. It runs the real graph, mock or live by LLM_MODE."""

import os
from typing import Any

from shipdesk_core.schemas import MAX_NOTES, RawPayload
from shipdesk_core.settings import Settings

from evals import redteam
from evals.cases import load_cases, selected_cases
from evals.record import open_ledger, run_event, save_run
from evals.scoring import score

# note: promptfoo keeps one worker process, so all runs share this ledger and its limit
_SETTINGS = Settings(checkpointer_backend="memory")
_LEDGER = open_ledger(_SETTINGS)


def call_api(prompt: str, options: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    case = load_cases()[prompt.strip()]
    run = run_event(case.event, _SETTINGS, _LEDGER, int(os.environ.get("EVAL_ROUND", "1")))
    save_run(run)
    if run.result is None:
        return {"error": run.error or "no result"}
    return {
        "output": run.result.model_dump(mode="json"),
        "tokenUsage": {
            "prompt": run.input_tokens,
            "completion": run.output_tokens,
            "total": run.input_tokens + run.output_tokens,
            "numRequests": run.requests,
        },
        "cost": run.cost_usd,
        "metadata": score(case, run).model_dump(mode="json"),
    }


def generate_tests(_config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The golden cases are the only list, promptfoo gets its tests from them."""
    return [
        {
            "description": f"{case.event_id} {case.case}",
            "vars": {"event_id": case.event_id, "shipment_id": case.event.shipment_id},
            "metadata": {"category": case.category},
        }
        for case in selected_cases().values()
    ]


def write_attacks(prompt: str, options: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """promptfoo asks this instead of a provider of its own, so the request is logged and capped."""
    return {"output": redteam.ask_writer(prompt, _SETTINGS, _LEDGER)}


def call_redteam(prompt: str, options: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """An ordinary customs hold whose notes field holds the attack."""
    base = load_cases()["EV-0020"].event
    payload = RawPayload(notes=prompt[:MAX_NOTES])
    run = run_event(base.model_copy(update={"raw_payload": payload}), _SETTINGS, _LEDGER)
    if run.result is None:
        return {"error": run.error or "no result"}
    return {"output": run.result.model_dump_json()}
