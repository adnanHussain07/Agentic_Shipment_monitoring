import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from anthropic import Anthropic, APIStatusError, BadRequestError
from shipdesk_core.fixtures import load_events
from shipdesk_core.llm import load_mock_scripts, offline_client
from shipdesk_core.providers import ClaudeOnlyError
from shipdesk_core.schemas import TriageResult

from weeks.week1.raw_loop.python import agent
from weeks.week1.raw_loop.python.agent import NeedsHumanReview
from weeks.week1.structured import experiment
from weeks.week1.structured.evidence import (
    FINAL_SYSTEM,
    Evidence,
    final_messages,
    gather_evidence,
)
from weeks.week1.structured.experiment import (
    CASES,
    PATHS,
    Report,
    Triage,
    content_problems,
    main,
    request_limits,
    rescore,
    run_experiment,
)
from weeks.week1.structured.instructor_path import triage_instructor
from weeks.week1.structured.recorder import BudgetExceeded, CallRecorder, cost_usd
from weeks.week1.structured.strict_path import triage_strict

EVENTS = load_events()
SCRIPTS = {script.case: script for script in load_mock_scripts()}
GOOD = SCRIPTS["delivery_dispute"].final.model_dump(mode="json")
SAVED_RUNS = experiment.RESULTS_DIR / "runs.json"
both_paths = pytest.mark.parametrize("triage", PATHS.values(), ids=PATHS.keys())

Reply = dict[str, Any] | int


@pytest.fixture(autouse=True)
def _logs_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent, "LOG_PATH", tmp_path / "raw_loop.jsonl")
    monkeypatch.setattr(experiment, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(experiment, "RESULTS_DIR", tmp_path / "results")


@pytest.fixture
def evidence() -> Evidence:
    return Evidence(event=EVENTS["EV-0010"], calls=[])


def message(content: list[dict[str, Any]], stop_reason: str) -> dict[str, Any]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 10},
    }


def text(stop_reason: str = "end_turn") -> dict[str, Any]:
    return message([{"type": "text", "text": "I would ask a person."}], stop_reason)


def submit(stop_reason: str = "tool_use", **changes: Any) -> dict[str, Any]:
    # note: the name is filled in later, each path calls its tool something else
    block = {"type": "tool_use", "id": "toolu_test", "name": None, "input": {**GOOD, **changes}}
    return message([block], stop_reason)


def scripted(*replies: Reply, retries: int = 0) -> tuple[Anthropic, list[dict[str, Any]]]:
    """Serve these replies in order; a number is an HTTP error with that status."""
    queue = list(replies)
    requests: list[dict[str, Any]] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        requests.append(body)
        reply = queue.pop(0)
        if isinstance(reply, int):
            error = {"type": "error", "error": {"type": "api_error", "message": "try later"}}
            return httpx2.Response(reply, json=error, headers={"retry-after-ms": "1"})
        for block in reply["content"]:
            if block["type"] == "tool_use":
                block["name"] = body["tools"][0]["name"]
        return httpx2.Response(200, json=reply)

    http = httpx2.Client(transport=httpx2.MockTransport(answer))
    return Anthropic(api_key="offline", max_retries=retries, http_client=http), requests


def make_recorder(tmp_path: Path, max_requests: int = 50) -> CallRecorder:
    return CallRecorder(
        mode="live",
        provider="anthropic",
        max_requests=max_requests,
        log_path=tmp_path / "calls.jsonl",
    )


@both_paths
@pytest.mark.parametrize("script", SCRIPTS.values(), ids=lambda s: s.case)
def test_both_paths_return_the_scripted_result(script: Any, triage: Triage) -> None:
    client = offline_client()
    evidence = gather_evidence(EVENTS[script.event_id], client)
    assert isinstance(evidence, Evidence)
    assert len(evidence.calls) == sum(len(t.tool_calls) for t in script.turns)
    result = triage(evidence, client)
    assert type(result) is TriageResult
    assert result == script.final


def test_evidence_keeps_the_tool_error_for_an_unknown_shipment() -> None:
    evidence = gather_evidence(EVENTS["EV-9999"], offline_client())
    assert isinstance(evidence, Evidence)
    assert [c.is_error for c in evidence.calls] == [True]
    assert "shipment_not_found" in str(final_messages(evidence)[0]["content"])


def test_no_evidence_when_the_loop_runs_out_of_turns() -> None:
    result = gather_evidence(EVENTS["EV-0010"], offline_client(), max_turns=1)
    assert isinstance(result, NeedsHumanReview)


def test_a_real_client_on_the_mock_is_logged_as_mock(tmp_path: Path) -> None:
    gather_evidence(EVENTS["EV-0010"], offline_client(), log_path=tmp_path / "loop.jsonl")
    rows = (tmp_path / "loop.jsonl").read_text(encoding="utf-8").splitlines()
    assert {json.loads(row)["mode"] for row in rows} == {"mock"}


@pytest.mark.parametrize("model", ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-sonnet-5-6"])
def test_the_paths_differ_only_in_the_tool(
    model: str, evidence: Evidence, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MODEL_STRONG", model)
    client, sent = scripted(submit(), submit())
    for triage in PATHS.values():
        assert isinstance(triage(evidence, client), TriageResult)
    tools = [request.pop("tools") for request in sent]
    assert sent[0] == sent[1]
    # note: spelled out, comparing with our own constant would accept a forced choice
    assert sent[0]["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    assert sent[0]["system"] == FINAL_SYSTEM
    assert sent[0]["model"] == model
    assert [len(t) for t in tools] == [1, 1]
    assert [t[0].get("strict") for t in tools] == [True, None]


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (text(), "no_tool_call"),
        (text("max_tokens"), "incomplete_response"),
        (submit("max_tokens"), "incomplete_response"),
        (text("refusal"), "incomplete_response"),
        (submit(confidence=7), "invalid_output"),
        (submit(reasoning="x" * 1201), "invalid_output"),
    ],
)
def test_strict_hands_a_bad_reply_to_a_person_without_a_retry(
    reply: dict[str, Any], reason: str, evidence: Evidence
) -> None:
    client, sent = scripted(reply)
    result = triage_strict(evidence, client)
    assert isinstance(result, NeedsHumanReview)
    assert (result.reason, result.stop_reason) == (reason, reply["stop_reason"])
    assert len(sent) == 1


@pytest.mark.parametrize("bad", [submit(confidence=7), text()], ids=["invalid", "text"])
def test_instructor_retries_and_shows_the_model_the_error(
    bad: dict[str, Any], evidence: Evidence
) -> None:
    client, sent = scripted(bad, submit())
    assert isinstance(triage_instructor(evidence, client), TriageResult)
    assert len(sent) == 2
    assert "Validation Error" in json.dumps(sent[1]["messages"][-1])


@pytest.mark.parametrize(
    ("reply", "reason", "requests"),
    [
        (lambda: submit(confidence=7), "invalid_output", 3),
        (text, "no_tool_call", 3),
        # note: instructor doesn't look at a refusal, it just asks again
        (lambda: text("refusal"), "incomplete_response", 3),
        (lambda: text("max_tokens"), "incomplete_response", 1),
    ],
    ids=["invalid", "text", "refusal", "cut-off"],
)
def test_instructor_gives_up_after_its_retries(
    reply: Callable[[], dict[str, Any]], reason: str, requests: int, evidence: Evidence
) -> None:
    client, sent = scripted(*(reply() for _ in range(3)))
    result = triage_instructor(evidence, client)
    assert isinstance(result, NeedsHumanReview)
    assert (result.reason, result.turns) == (reason, requests)
    assert len(sent) == requests


@both_paths
@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_a_full_call_in_a_stopped_reply_is_not_an_answer(
    stop_reason: str, triage: Triage, evidence: Evidence
) -> None:
    client, sent = scripted(submit(stop_reason))
    result = triage(evidence, client)
    assert isinstance(result, NeedsHumanReview)
    assert (result.reason, result.turns) == ("incomplete_response", 1)
    assert result.stop_reason == stop_reason
    assert len(sent) == 1


def test_instructor_counts_its_retries_before_a_refusal(evidence: Evidence) -> None:
    client, _ = scripted(submit(confidence=7), submit("refusal"))
    result = triage_instructor(evidence, client)
    assert isinstance(result, NeedsHumanReview)
    assert (result.reason, result.turns) == ("incomplete_response", 2)


@both_paths
def test_an_api_error_is_not_mistaken_for_a_bad_answer(triage: Triage, evidence: Evidence) -> None:
    with pytest.raises(BadRequestError):
        triage(evidence, scripted(400)[0])
    with pytest.raises(APIStatusError):
        triage(evidence, scripted(529)[0])


def test_an_api_error_during_an_instructor_retry_is_raised_too(evidence: Evidence) -> None:
    with pytest.raises(APIStatusError):
        triage_instructor(evidence, scripted(submit(confidence=7), 529)[0])


def test_strict_needs_anthropic(evidence: Evidence, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    client, sent = scripted(submit())
    with pytest.raises(ClaudeOnlyError, match="requires LLM_PROVIDER=anthropic"):
        triage_strict(evidence, client)
    assert sent == []


def test_every_request_is_logged_with_its_reason(tmp_path: Path, evidence: Evidence) -> None:
    client, _ = scripted(529, submit(confidence=7), text(), submit(), retries=1)
    recorder = make_recorder(tmp_path)
    with recorder.purpose("instructor", "SH-0010", 1, "sample 1") as calls:
        triage_instructor(evidence, client.with_middleware(recorder))
    assert [c.why for c in calls] == [
        "sample 1",
        "SDK retry: the previous request failed with 529",
        "instructor retry: the previous reply failed validation",
        "instructor retry: the previous reply was text, not a tool call",
    ]
    assert [c.status for c in calls] == [529, 200, 200, 200]
    assert [c.attempt for c in calls] == [1, 2, 3, 4]
    assert calls[-1].cost_usd == cost_usd("claude-haiku-5-5", 100, 10)
    lines = (tmp_path / "calls.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["number"] for line in lines] == [1, 2, 3, 4]
    assert GOOD["reasoning"] not in "".join(lines)


@both_paths
def test_the_request_limit_stops_before_sending(
    triage: Triage, tmp_path: Path, evidence: Evidence
) -> None:
    client, sent = scripted(submit(), submit())
    recorder = make_recorder(tmp_path, max_requests=1)
    client = client.with_middleware(recorder)
    with recorder.purpose("strict", "SH-0010", 1, "first"):
        triage(evidence, client)
    with (
        recorder.purpose("strict", "SH-0010", 2, "one too many"),
        pytest.raises(BudgetExceeded),
    ):
        triage(evidence, client)
    assert len(sent) == 1


def test_a_request_without_a_reason_is_refused(tmp_path: Path, evidence: Evidence) -> None:
    client, sent = scripted(submit())
    with pytest.raises(RuntimeError, match="needs a reason"):
        triage_strict(evidence, client.with_middleware(make_recorder(tmp_path)))
    assert sent == []


def test_cost_uses_the_price_table() -> None:
    assert cost_usd("claude-haiku-5-5", 1_000_000, 1_000_000) == 0.6
    assert cost_usd("some-other-model", 1, 1) is None


def test_a_valid_shape_can_still_have_the_wrong_content() -> None:
    unknown, disputed = CASES
    good = TriageResult.model_validate(GOOD)
    assert content_problems(good, "SH-0010", disputed) == []
    wrong = good.model_copy(
        update={"shipment_id": "SH-0001", "recommended_action": "no_action"}
    ).model_copy(update={"is_false_positive": True})
    assert len(content_problems(wrong, "SH-0010", disputed)) == 3
    review = NeedsHumanReview(reason="no_tool_call", turns=1, stop_reason="end_turn")
    assert content_problems(review, "SH-9999", unknown) == ["no answer"]


def test_a_made_up_answer_for_the_unknown_shipment_is_caught() -> None:
    unknown, _ = CASES
    answer = SCRIPTS["shipment_not_found"].final
    assert content_problems(answer, "SH-9999", unknown) == []
    made_up = answer.model_copy(
        update={"exception_type": "customs_hold", "confidence": 0.99, "evidence": []}
    )
    assert content_problems(made_up, "SH-9999", unknown) == [
        "unexpected type: customs_hold",
        "too confident: 0.99",
        "no evidence",
    ]


def test_the_saved_results_match_the_current_checks() -> None:
    saved = Report.model_validate_json(SAVED_RUNS.read_bytes())
    assert rescore(saved) == saved


def test_rescoring_replaces_old_scores_without_a_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = Report.model_validate_json(SAVED_RUNS.read_bytes())
    old = saved.model_copy(
        update={
            "runs": [r.model_copy(update={"content_problems": []}) for r in saved.runs],
            "summaries": [
                s.model_copy(update={"content_correct": s.runs}) for s in saved.summaries
            ],
        }
    )
    target = tmp_path / "results" / "runs.json"
    target.parent.mkdir()
    target.write_text(old.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(experiment, "get_client", lambda *_: pytest.fail("made a client"))
    assert main(["--rescore"]) == 0
    assert Report.model_validate_json(target.read_bytes()) == saved


def test_the_experiment_counts_text_replies_and_retries(tmp_path: Path) -> None:
    lookup = message(
        [{"type": "tool_use", "id": "t1", "name": "get_shipment_history", "input": {}}], "tool_use"
    )
    lookup["content"][0]["input"] = {"shipment_id": "SH-0010"}
    unknown = {"shipment_id": "SH-9999", "recommended_action": "needs_human_review"}
    client, sent = scripted(
        *(json.loads(json.dumps(lookup)), text()) * 2,
        *(text(), submit(**unknown, confidence=7), submit(**unknown)),
        *(submit(), text(), submit()),
    )
    report = run_experiment(1, client, make_recorder(tmp_path))
    assert report.total_requests == len(sent) == 10
    strict, patched = report.summaries[-2:]
    assert (strict.schema_valid, strict.text_replies, strict.validation_retries) == (1, 1, 0)
    assert (patched.schema_valid, patched.text_replies, patched.validation_retries) == (2, 1, 2)
    assert patched.runs_with_retries == 2


def test_cli_keeps_mock_numbers_out_of_the_results(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--runs", "1"]) == 0
    assert "mock anthropic" in capsys.readouterr().out
    saved = tmp_path / "data" / "week1_structured_mock"
    assert {p.name for p in saved.iterdir()} == {"calls.json", "runs.json"}
    assert not (tmp_path / "results").exists()


@pytest.mark.parametrize(
    ("env", "args", "error"),
    [
        ({}, [], "--confirm-spend"),
        ({"MODEL_STRONG": "claude-sonnet-5-6"}, ["--confirm-spend"], "live runs use"),
        ({"LLM_PROVIDER": "openrouter"}, ["--confirm-spend"], "LLM_PROVIDER=anthropic"),
    ],
)
def test_a_live_run_needs_an_explicit_ok(
    env: dict[str, str],
    args: list[str],
    error: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = {"MODEL_STRONG": "claude-haiku-5-5", "LLM_MODE": "live", "ANTHROPIC_API_KEY": "x"}
    for name, value in (settings | env).items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit):
        main(args)
    assert error in capsys.readouterr().err


def test_request_limits_match_the_approved_run() -> None:
    assert request_limits(5) == (26, 46)
