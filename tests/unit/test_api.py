"""The API in mock mode: who may do what, what a stream shows, and events that wait for triage."""

import datetime as dt
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml
from anthropic import APIConnectionError
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from shipdesk_core.paths import repo_root
from shipdesk_core.settings import Settings

from app.api import desk as desk_module
from app.api.auth import add_user
from app.api.desk import LIST_LIMIT, MAX_TRIES, Cases, Desk, PendingWorker
from app.api.main import create_app
from app.api.reports import Costs, eval_results
from app.api.reports import costs as costs_file
from app.graph.checkpointer import DatabaseUnavailable, database_url, open_persistence
from app.graph.runner import RunRefused
from app.mcp_server.main import main as mcp_main
from app.tools.gateway import InProcessTools
from scripts import bench_cost
from tests.graph_helpers import EVENTS, ScriptedMessages, client_with, open_runner

Headers = dict[str, str]


@pytest.fixture
def api() -> Iterator[TestClient]:
    # note: the worker sleeps, a test runs it by hand
    with TestClient(create_app(Settings(pending_poll_seconds=3600))) as client:
        yield client


def bench_numbers() -> Costs:
    return bench_cost.as_text(*bench_cost.load(bench_cost.FOLDER))[1]


def desk_of(api: TestClient) -> Desk:
    desk: Desk = api.app.state.desk  # type: ignore[attr-defined]
    return desk


def login(api: TestClient, name: str = "Sam", *, approver: bool = True, **more: Any) -> Headers:
    token = add_user(desk_of(api).store, name, can_approve=approver, **more)
    return {"Authorization": f"Bearer {token}"}


def body(event_id: str) -> dict[str, Any]:
    return EVENTS[event_id].model_dump(mode="json")


def stream(api: TestClient, event_id: str, headers: Headers) -> list[tuple[str, dict[str, Any]]]:
    answer = api.post("/triage/stream", json=body(event_id), headers=headers)
    assert answer.headers["content-type"].startswith("text/event-stream")
    events = []
    for block in answer.text.strip().split("\n\n"):
        name, data = block.split("\n")
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


ENDPOINTS = [
    ("GET", "/me"),
    ("POST", "/ingest"),
    ("POST", "/triage/stream"),
    ("GET", "/triage/x"),
    ("POST", "/triage/x/resume"),
    ("POST", "/triage/x/continue"),
    ("GET", "/cases"),
    ("GET", "/samples"),
    ("POST", "/samples/EV-0007/stream"),
    ("GET", "/evals"),
    ("GET", "/costs"),
]


@pytest.mark.parametrize(("method", "path"), ENDPOINTS)
def test_nothing_works_without_a_token(api: TestClient, method: str, path: str) -> None:
    sent = body("EV-0007") if path in ("/ingest", "/triage/stream") else {"decision": "approved"}
    headers: list[Headers] = [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Basic YTpi"},
    ]
    for header in headers:
        assert api.request(method, path, json=sent, headers=header).status_code == 401


def test_every_endpoint_is_in_the_list_above(api: TestClient) -> None:
    routes = {(m, r.path) for r in api.app.routes for m in r.methods}  # type: ignore[attr-defined]
    listed = {
        (m, p.replace("/x", "/{thread_id}").replace("EV-0007", "{event_id}")) for m, p in ENDPOINTS
    }
    assert routes - {("HEAD", "/healthz")} == listed | {("GET", "/healthz")}


def test_a_token_ends_when_it_expires_is_replaced_or_removed(api: TestClient) -> None:
    old = login(api)
    assert api.get("/cases", headers=old).status_code == 200
    new = login(api)
    assert api.get("/cases", headers=old).status_code == 401
    assert desk_of(api).store.drop_token("Sam")
    assert api.get("/cases", headers=new).status_code == 401
    expired = login(api, valid_for=dt.timedelta(seconds=-1))
    assert api.get("/cases", headers=expired).status_code == 401


def test_the_token_itself_is_not_stored(api: TestClient) -> None:
    token = login(api)["Authorization"].removeprefix("Bearer ")
    [row] = desk_of(api).store._db.run("SELECT * FROM api_tokens", {})
    assert token not in str(row)


def test_the_name_of_the_approver_comes_from_the_login(api: TestClient) -> None:
    sam, kim = login(api), login(api, "Kim", approver=False)
    name, result = stream(api, "EV-0007", kim)[-1]
    assert (name, result["status"]) == ("result", "awaiting_approval")
    path = f"/triage/{result['thread_id']}/resume"
    # note: whoever started the run can't approve it without that right
    assert api.post(path, json={"decision": "approved"}, headers=kim).status_code == 403
    for forged in ({"by": "Boss"}, {"decided_by": "Boss"}, {"name": "Boss"}):
        answer = api.post(path, json={"decision": "approved"} | forged, headers=sam)
        assert answer.status_code == 422
    done = api.post(f"{path}?by=Boss", json={"decision": "approved"}, headers=sam)
    assert done.json()["decision"]["by"] == "Sam"
    assert done.json()["execution"]["status"] == "recorded_stub"
    assert api.post(path, json={"decision": "rejected"}, headers=sam).status_code == 409
    [closed] = api.get("/cases", headers=kim).json()["closed"]
    assert closed["decided_by"] == "Sam"


def test_me_says_who_is_signed_in_and_nothing_else(api: TestClient) -> None:
    for name, approver in (("Sam", True), ("Kim", False)):
        headers = login(api, name, approver=approver)
        answer = api.get("/me", headers=headers)
        assert answer.json() == {"name": name, "can_approve": approver}
        token = headers["Authorization"].removeprefix("Bearer ")
        [row] = desk_of(api).store._db.run(
            "SELECT * FROM api_tokens WHERE name = :name", {"name": name}
        )
        sent = answer.text + str(answer.headers)
        assert token not in sent
        assert row["token_hash"] not in sent


def test_me_follows_a_changed_right_and_an_ended_token(api: TestClient) -> None:
    old = login(api)
    new = login(api, approver=False)
    assert api.get("/me", headers=old).status_code == 401
    assert api.get("/me", headers=new).json()["can_approve"] is False
    expired = login(api, valid_for=dt.timedelta(seconds=-1))
    assert api.get("/me", headers=expired).status_code == 401


def test_a_stream_shows_progress_and_ends_with_the_checked_result(api: TestClient) -> None:
    events = stream(api, "EV-0003", login(api))
    assert events[0][0] == "started"
    assert {name for name, _ in events[1:-1]} == {"progress"}
    steps = [data["step"] for _, data in events[1:-1]]
    assert steps[:5] == ["pre_classify", "model", "model", "model", "dhl_agent"]
    assert steps[5:] == ["human_approval", "executor", "close_case"]
    asked = [data["turn"]["tools"] for _, data in events[1:-1] if data["step"] == "model"]
    calendar = "check_customs_calendar"
    assert asked == [["get_shipment_history"], [calendar, calendar], ["submit_triage_result"]]
    name, result = events[-1]
    assert (name, result["status"]) == ("result", "finished")
    assert result["result"]["recommended_action"] == "escalate_carrier"


def test_a_failed_stream_says_what_to_continue_but_not_why(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = client_with(ScriptedMessages(RuntimeError("secret path C:/x")))
    monkeypatch.setattr(desk_module, "get_client", lambda *_: broken)
    headers = login(api)
    events = stream(api, "EV-0003", headers)
    assert events[-1] == (
        "error",
        {"message": "the run failed", "thread_id": events[0][1]["thread_id"]},
    )
    monkeypatch.undo()
    monkeypatch.setenv("LLM_MODE", "mock")
    path = f"/triage/{events[0][1]['thread_id']}/continue"
    assert api.post(path, headers=headers).json()["status"] == "finished"


def test_unknown_runs_and_bad_events(api: TestClient) -> None:
    headers = login(api)
    assert api.get("/triage/nope", headers=headers).status_code == 404
    decision = {"decision": "approved"}
    assert api.post("/triage/nope/resume", json=decision, headers=headers).status_code == 404
    bad = body("EV-0007") | {"shipment_id": "x"}
    assert api.post("/triage/stream", json=bad, headers=headers).status_code == 422
    wrong_carrier = body("EV-0007") | {"carrier": "maersk"}
    assert api.post("/ingest", json=wrong_carrier, headers=headers).status_code == 422
    huge = body("EV-0007") | {"raw_payload": {"notes": "x" * 100_000}}
    assert api.post("/ingest", json=huge, headers=headers).status_code == 413


def test_health_needs_no_token(api: TestClient) -> None:
    assert api.get("/healthz").json() == {"status": "ok"}
    assert api.get("/docs").status_code == api.get("/openapi.json").status_code == 404


def test_waiting_events_are_triaged_once(api: TestClient) -> None:
    headers, desk = login(api), desk_of(api)
    worker = PendingWorker(desk, 1)
    for event_id in ("EV-0007", "EV-0003"):
        assert api.post("/ingest", json=body(event_id), headers=headers).status_code == 202
    listed = api.get("/cases", headers=headers).json()
    assert [c["event"]["event_id"] for c in listed["not_triaged"]] == ["EV-0007", "EV-0003"]
    worker.run_once()
    worker.run_once()
    listed = api.get("/cases", headers=headers).json()
    assert listed["not_triaged"] == []
    assert [c["thread_id"] for c in listed["open"]] == ["event-EV-0007"]
    assert [c["thread_id"] for c in listed["closed"]] == ["event-EV-0003"]


def test_a_run_that_was_cut_off_is_continued_not_repeated(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = desk_of(api)
    desk.ingest(EVENTS["EV-0003"])
    broken = client_with(ScriptedMessages(RuntimeError("killed")))
    with monkeypatch.context() as patch, pytest.raises(RuntimeError):
        patch.setattr(desk_module, "get_client", lambda *_: broken)
        desk.triage_pending(EVENTS["EV-0003"])
    view = desk.view("event-EV-0003")
    assert view and view.status == "unfinished"
    # note: a new worker, like after a restart
    PendingWorker(desk, 1).run_once()
    view = desk.view("event-EV-0003")
    assert view and view.status == "finished"
    assert desk.store.not_triaged(9) == []


def test_an_event_that_keeps_failing_does_not_block_the_others(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = desk_of(api)
    desk.ingest(EVENTS["EV-0007"])
    desk.ingest(EVENTS["EV-0003"])
    real = desk.triage_pending

    def triage(event: Any) -> None:
        if event.event_id == "EV-0007":
            raise RunRefused("no")
        real(event)

    monkeypatch.setattr(desk, "triage_pending", triage)
    worker = PendingWorker(desk, 1)
    for _ in range(MAX_TRIES):
        worker.run_once()
    [left] = desk.store.not_triaged(9)
    assert (left.event.event_id, left.status) == ("EV-0007", "failed")


def test_live_mode_needs_a_reason() -> None:
    settings = Settings(llm_mode="live", anthropic_api_key=SecretStr("k"))
    with open_persistence(settings) as persistence, pytest.raises(ValidationError, match="reason"):
        Desk(settings, persistence, InProcessTools(persistence))


@pytest.mark.parametrize("url", ["", "postgresql://agent:agent@postgres:5432/agentdb"])
def test_nothing_starts_with_the_old_or_no_password(
    url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CHECKPOINTER_BACKEND", "postgres")
    monkeypatch.setenv("DATABASE_URL", url)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    with pytest.raises(DatabaseUnavailable, match="setup_env"):
        database_url(settings)
    with pytest.raises(DatabaseUnavailable), open_persistence(settings):
        pass
    with pytest.raises(DatabaseUnavailable), TestClient(create_app(settings)):
        pass
    if url:
        assert mcp_main(["--transport", "http"]) == 1
        assert "setup_env" in capsys.readouterr().err


def test_the_url_is_built_from_the_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL")
    settings = Settings(_env_file=None, postgres_password=SecretStr("p@ss/word"))  # type: ignore[call-arg]
    assert database_url(settings) == "postgresql://agent:p%40ss%2Fword@127.0.0.1:5432/agentdb"


def test_the_compose_file_keeps_its_promises() -> None:
    text = (repo_root() / "docker-compose.yml").read_text(encoding="utf-8")
    services = yaml.safe_load(text)["services"]
    ports = [p for s in services.values() for p in s.get("ports", [])]
    assert ports
    assert all(p.startswith("127.0.0.1:") for p in ports)
    assert "agent:agent" not in text
    assert "ports" not in services["mcp"]
    assert services["mcp"]["networks"] == ["inside"]
    for name in ("api", "mcp"):
        service = services[name]
        assert service["init"] and service["read_only"] and service["cap_drop"] == ["ALL"]
        assert service["mem_limit"] and service["cpus"] and service["pids_limit"]


def test_the_image_has_no_evals_no_env_and_no_root() -> None:
    dockerfile = (repo_root() / "Dockerfile").read_text(encoding="utf-8")
    syncs = [line for line in dockerfile.splitlines() if " uv sync " in line]
    assert syncs and all("--no-default-groups" in line for line in syncs)
    assert "\nUSER desk\n" in dockerfile
    listed = Path(repo_root() / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert listed[1] == "*"
    assert not any(line.startswith("!.") for line in listed)
    # note: saved results only. no code and no answers of the model
    evals = [line for line in listed if line.startswith("!") and "evals" in line]
    assert evals and all(line.endswith("/report.json") for line in evals)


def test_one_bad_event_does_not_stop_the_others(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk, real = desk_of(api), Desk.start

    def start(self: Desk, event: Any, *more: Any) -> Any:
        if event.event_id == "EV-0003":
            raise KeyError("a mistake in our code")
        return real(self, event, *more)

    monkeypatch.setattr(Desk, "start", start)
    for event_id in ("EV-0003", "EV-0007"):
        desk.ingest(EVENTS[event_id])
    worker = PendingWorker(desk, 1)
    worker.run_once()
    assert desk.view("event-EV-0007")
    for _ in range(MAX_TRIES):
        worker.run_once()
    assert [(c.event.event_id, c.status) for c in desk.cases().not_triaged] == [
        ("EV-0003", "failed")
    ]


def test_failed_events_do_not_hide_new_ones(api: TestClient) -> None:
    desk = desk_of(api)
    for number in range(LIST_LIMIT):
        event_id = f"EV-{5000 + number}"
        desk.ingest(EVENTS["EV-0003"].model_copy(update={"event_id": event_id}))
        desk.store.set_pending(event_id, "failed")
    desk.ingest(EVENTS["EV-0007"])
    PendingWorker(desk, 1).run_once()
    assert desk.view("event-EV-0007")


def test_an_outage_does_not_use_up_the_tries(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = desk_of(api)
    desk.ingest(EVENTS["EV-0007"])
    worker = PendingWorker(desk, 1)

    def down(*_: Any) -> None:
        raise APIConnectionError(request=httpx2.Request("POST", "https://example.com"))

    with monkeypatch.context() as patch:
        patch.setattr(Desk, "start", down)
        for _ in range(MAX_TRIES + 2):
            worker.run_once()
    worker.run_once()
    assert desk.view("event-EV-0007")


@pytest.mark.parametrize(
    "change", [{"raw_payload": {"notes": "a\x00b"}}, {"carrier": "maersk"}], ids=["null", "carrier"]
)
@pytest.mark.parametrize("path", ["/ingest", "/triage/stream"])
def test_a_wrong_event_is_refused_at_every_door(
    api: TestClient, path: str, change: dict[str, Any]
) -> None:
    answer = api.post(path, json=body("EV-0007") | change, headers=login(api))
    assert answer.status_code == 422
    assert desk_of(api).cases() == Cases(not_triaged=[], open=[], closed=[])


def test_a_sample_runs_like_any_event(api: TestClient) -> None:
    headers = login(api, approver=False)
    found = api.get("/samples", headers=headers).json()
    assert found["mode"] == "mock"
    assert {e["event_id"] for e in found["events"]} == set(EVENTS)
    answer = api.post("/samples/EV-0007/stream", headers=headers)
    last = json.loads(answer.text.strip().split("\ndata: ")[-1])
    assert (last["event_id"], last["status"]) == ("EV-0007", "awaiting_approval")
    assert api.post("/samples/EV-1234/stream", headers=headers).status_code == 404


def test_a_sample_never_costs_money(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(pending_poll_seconds=3600)
    with TestClient(create_app(settings)) as api:
        headers = login(api)

        def started(*_: Any, **__: Any) -> None:
            raise AssertionError("a run was started")

        monkeypatch.setattr(Desk, "start", started)
        settings.llm_mode = "live"
        assert api.post("/samples/EV-0007/stream", headers=headers).status_code == 409


def test_the_eval_results_are_live_runs_newest_first(api: TestClient) -> None:
    runs = api.get("/evals", headers=login(api)).json()["runs"]
    assert runs[0]["name"] == "phase09/final"
    assert runs[0]["total"] == {"passed": 96, "runs": 99}
    assert [f["event_id"] for f in runs[0]["unsafe_failures"]] == ["EV-0032"]
    assert runs[0]["failed_because"]
    assert not {"mock", "phase09/redteam"} & {r["name"] for r in runs}
    # note: text of a model has no place in this answer
    assert "reasoning" not in json.dumps(runs)


def test_the_costs_are_the_ones_in_the_report(api: TestClient) -> None:
    costs = api.get("/costs", headers=login(api)).json()
    text = (repo_root() / "docs" / "benchmarks" / "cost.md").read_text(encoding="utf-8")
    assert f"${costs['uncached_usd']:.6f} to ${costs['cached_usd']:.6f}" in text
    assert f"caching saves {costs['caching_saves']:.0%}" in text
    assert f"Routing saves {costs['routing_saves']:.0%}" in text
    assert costs == bench_numbers().model_dump(mode="json")


def test_missing_reports_are_no_error(tmp_path: Path) -> None:
    assert eval_results(tmp_path).runs == []
    assert costs_file(tmp_path / "cost.json") is None


def test_a_watched_run_gives_the_same_result() -> None:
    with open_runner() as (runner, _):
        plain = runner.start(EVENTS["EV-0003"])
        watched = runner.start(EVENTS["EV-0003"], report=lambda _: None)
    assert plain.result == watched.result
