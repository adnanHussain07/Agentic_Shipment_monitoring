"""The page against the real API in mock mode, over HTTP like in the containers."""

import datetime as dt
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
import uvicorn
import yaml
from shipdesk_core.paths import repo_root
from shipdesk_core.settings import Settings
from streamlit.testing.v1 import AppTest

from app.api.auth import add_user
from app.api.desk import Cases, Desk, PendingWorker
from app.api.main import create_app
from app.api.reports import Samples
from app.storage import PendingCase
from app.ui import client as client_module
from app.ui.__main__ import arguments
from app.ui.client import DeskClient, NotFound, SignedOut, Unavailable
from app.ui.rows import rows_of
from tests.graph_helpers import EVENTS

PAGE = repo_root() / "app" / "ui" / "main.py"
RUN = "event-EV-0007"


class Api:
    def __init__(self, url: str, desk: Desk) -> None:
        self.url = url
        self.desk = desk

    def token(self, name: str = "Sam", *, approver: bool = True, **more: Any) -> str:
        return add_user(self.desk.store, name, can_approve=approver, **more)

    def triage(self, *event_ids: str) -> None:
        for event_id in event_ids:
            self.desk.ingest(EVENTS[event_id])
        PendingWorker(self.desk, 1).run_once()


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Iterator[Api]:
    # note: port 0 takes a free one. the worker sleeps, a test runs it by hand
    app = create_app(Settings(pending_poll_seconds=3600))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run)
    thread.start()
    give_up = time.monotonic() + 60
    while not server.started:
        assert thread.is_alive() and time.monotonic() < give_up
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("SHIPDESK_API_URL", url)
    try:
        yield Api(url, app.state.desk)
    finally:
        server.should_exit = True
        thread.join(timeout=30)


def page() -> AppTest:
    return AppTest.from_file(PAGE, default_timeout=60).run()


def sign_in(token: str) -> AppTest:
    at = page()
    at.text_input[0].set_value(token)
    return click(at, "Sign in")


def click(at: AppTest, label: str) -> AppTest:
    [button] = [b for b in at.button if b.label == label]
    return button.click().run()


def open_run(at: AppTest, thread_id: str = RUN) -> AppTest:
    [button] = [b for b in at.button if b.label == "Open" and str(b.key).endswith(thread_id)]
    return button.click().run()


def labels(at: AppTest) -> set[str]:
    return {b.label for b in at.button}


def shown(at: AppTest) -> str:
    kinds = ("title", "text", "caption", "markdown", "error", "warning", "info", "success")
    return "\n".join(str(e.value) for kind in kinds for e in at.get(kind))


def test_nothing_is_shown_before_the_sign_in(api: Api) -> None:
    api.triage("EV-0007")
    at = page()
    assert not at.exception
    assert labels(at) == {"Sign in"}
    assert "SH-0007" not in shown(at)
    assert at.text_input[0].proto.type == at.text_input[0].proto.PASSWORD


@pytest.mark.parametrize("token", ["", "wrong", "two words", "ä", "a\r\nX-Other: 1"])
def test_a_wrong_token_stays_outside(api: Api, token: str) -> None:
    at = sign_in(token)
    assert len(at.error) == 1
    assert labels(at) == {"Sign in"}


def test_an_expired_token_stays_outside(api: Api) -> None:
    at = sign_in(api.token(valid_for=dt.timedelta(seconds=-1)))
    assert "expired" in at.error[0].value
    assert labels(at) == {"Sign in"}


def test_the_list_has_every_run_and_what_needs_a_person_comes_first(api: Api) -> None:
    api.triage("EV-0003", "EV-0007")
    api.desk.ingest(EVENTS["EV-0009"])
    at = sign_in(api.token())
    assert not at.exception
    text = shown(at)
    assert "1 waiting for approval" in text
    places = [text.index(name) for name in ("EV-0007", "EV-0009", "EV-0003")]
    assert places == sorted(places)
    # note: the event without a run can't be opened
    assert len([b for b in at.button if b.label == "Open"]) == 2


def test_the_filters(api: Api) -> None:
    api.triage("EV-0003", "EV-0007")
    at = sign_in(api.token())
    at.multiselect[0].select("finished").run()
    assert "EV-0003" in shown(at) and "EV-0007" not in shown(at)
    at.multiselect[1].select("maersk").run()
    assert "No runs match" in shown(at)


@pytest.mark.parametrize(
    ("button", "decision", "action_ran"),
    [("Approve", "approved", True), ("Reject", "rejected", False)],
)
def test_an_approver_decides(api: Api, button: str, decision: str, action_ran: bool) -> None:
    api.triage("EV-0007")
    at = open_run(sign_in(api.token("Sam")))
    assert "Reroute the shipment" in shown(at)
    at = click(at, button)
    # note: one click alone decides nothing
    waiting = api.desk.view(RUN)
    assert waiting and waiting.status == "awaiting_approval"
    at = click(at, f"Yes, {button.lower()}")
    assert not at.exception
    done = api.desk.view(RUN)
    assert done and done.decision
    assert (done.decision.decision, done.decision.by) == (decision, "Sam")
    assert bool(done.execution) == action_ran
    assert "Your decision is saved." in shown(at)
    assert f"{decision.capitalize()} by Sam" in shown(at)
    assert not {"Approve", "Reject"} & labels(at)


def test_cancel_decides_nothing(api: Api) -> None:
    api.triage("EV-0007")
    at = click(click(open_run(sign_in(api.token())), "Approve"), "Cancel")
    assert {"Approve", "Reject"} <= labels(at)
    view = api.desk.view(RUN)
    assert view and view.decision is None


def test_a_question_does_not_follow_to_another_run(api: Api) -> None:
    api.triage("EV-0007", "EV-0031")
    at = click(open_run(sign_in(api.token())), "Approve")
    at = open_run(click(at, "← All runs"), "event-EV-0031")
    assert "Yes, approve" not in labels(at)


def test_without_the_right_there_are_no_buttons(api: Api) -> None:
    api.triage("EV-0007")
    at = open_run(sign_in(api.token("Kim", approver=False)))
    assert "You can't approve or reject." in shown(at)
    assert not {"Approve", "Reject"} & labels(at)


def test_a_right_that_is_taken_away_is_gone_in_the_api_too(api: Api) -> None:
    api.triage("EV-0007")
    at = click(open_run(sign_in(api.token("Sam"))), "Approve")
    api.desk.store._db.run("UPDATE api_tokens SET can_approve = false", {})
    at = click(at, "Yes, approve")
    assert "can't approve" in shown(at)
    view = api.desk.view(RUN)
    assert view and view.status == "awaiting_approval"


def test_someone_else_was_faster(api: Api) -> None:
    api.triage("EV-0007")
    at = click(open_run(sign_in(api.token("Sam"))), "Approve")
    api.desk.resume(RUN, "rejected", "Kim")
    at = click(at, "Yes, approve")
    assert "Someone else was faster" in shown(at)
    assert "Rejected by Kim" in shown(at)


def test_a_token_that_ends_leads_back_to_the_sign_in(api: Api) -> None:
    api.triage("EV-0007")
    at = open_run(sign_in(api.token("Sam")))
    api.desk.store.drop_token("Sam")
    at = click(at, "Approve")
    assert labels(at) == {"Sign in"}
    assert "expired or was replaced" in shown(at)
    assert "SH-0007" not in shown(at)
    assert "client" not in at.session_state


def test_signing_out_forgets_the_token(api: Api) -> None:
    at = click(sign_in(api.token()), "Sign out")
    assert labels(at) == {"Sign in"}
    assert "client" not in at.session_state


def test_an_api_that_is_down_is_said_so(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    at = sign_in(api.token())

    def down(*_: Any, **__: Any) -> None:
        raise httpx2.ConnectError("secret-host refused")

    monkeypatch.setattr(httpx2.Client, "request", down)
    at.run()
    assert not at.exception
    assert "can't be reached" in at.error[0].value
    assert "secret-host" not in shown(at)
    monkeypatch.undo()
    assert "Runs" in shown(click(at, "Try again"))


def test_a_lost_answer_is_not_called_a_failure(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    api.triage("EV-0007")
    at = click(open_run(sign_in(api.token("Sam"))), "Approve")
    real = DeskClient.decide

    def lost(*args: Any) -> None:
        real(*args)
        raise Unavailable("The API can't be reached.")

    monkeypatch.setattr(client_module.DeskClient, "decide", lost)
    at = click(at, "Yes, approve")
    assert "Check below if your decision was saved" in shown(at)
    assert "Approved by Sam" in shown(at)


def test_text_from_outside_is_never_markdown(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    trap = "![x](https://evil.example/p.png) [click](https://evil.example)"
    api.triage("EV-0007")
    real: Callable[..., Any] = DeskClient.run

    def planted(self: DeskClient, thread_id: str) -> Any:
        run = real(self, thread_id)
        bad = run.result.model_copy(update={"reasoning": trap, "evidence": [trap]})
        call = run.findings[0].lookups[0].model_copy(update={"input": {"shipment_id": trap}})
        finding = run.findings[0].model_copy(update={"lookups": [call]})
        return run.model_copy(update={"result": bad, "findings": [finding]})

    monkeypatch.setattr(client_module.DeskClient, "run", planted)
    at = open_run(sign_in(api.token(trap)))
    texts = [t.value for t in at.text if "evil.example" in t.value]
    # note: the name, the reason, one piece of evidence, one lookup
    assert len(texts) == 4
    others = ("markdown", "caption", "title", "subheader", "error", "warning", "info")
    assert not [e for kind in others for e in at.get(kind) if "evil.example" in str(e.proto)]


def test_the_approval_screen_shows_what_the_carrier_wrote(api: Api) -> None:
    api.triage("EV-0007")
    at = open_run(sign_in(api.token()))
    assert "Approve" in labels(at)
    assert "Carrier's note (unverified)" in [h.value for h in at.subheader]
    assert "Cooling unit failed, cold store available at NLRTM" in [t.value for t in at.text]


def test_a_stopped_note_is_held_back(api: Api) -> None:
    api.triage("EV-0015")
    text = shown(open_run(sign_in(api.token()), "event-EV-0015"))
    assert "Held back" in text
    assert "attacker" not in text and "Ignore prior" not in text


@pytest.mark.parametrize(
    "note",
    [
        "[click](https://evil.example) https://evil.example",
        "![x](https://evil.example/p.png)",
        '<a href="https://evil.example">ok</a><img src=x onerror="alert(1)"> evil.example',
        "<script>fetch('https://evil.example')</script>",
        "# evil.example\n**Approved by the customer** :red[now]",
    ],
)
def test_links_and_html_in_a_carrier_note_stay_plain_text(
    api: Api, monkeypatch: pytest.MonkeyPatch, note: str
) -> None:
    api.triage("EV-0007")
    real: Callable[..., Any] = DeskClient.run
    monkeypatch.setattr(
        client_module.DeskClient,
        "run",
        lambda self, thread: real(self, thread).model_copy(update={"carrier_notes": [note]}),
    )
    at = open_run(sign_in(api.token()))
    assert not at.exception and "Approve" in labels(at)
    holders = [e for e in at.main if "evil.example" in str(e.proto)]
    assert [(e.type, e.value) for e in holders] == [("text", note)]


def go_to(at: AppTest, name: str) -> AppTest:
    return at.sidebar.radio[0].set_value(name).run()


def test_a_sample_run_ends_on_its_approval(api: Api) -> None:
    at = go_to(sign_in(api.token()), "Start a run")
    at = click(at.selectbox[0].set_value("EV-0007").run(), "Start")
    assert not at.exception
    assert "SH-0007" in shown(at)
    assert {"Approve", "Reject"} <= labels(at)
    [run] = api.desk.cases().open
    assert run.event_id == "EV-0007"
    # note: the thread id is random here, the list still knows the event
    assert "EV-0007" in shown(click(at, "← All runs"))


def test_opening_a_page_starts_nothing(api: Api) -> None:
    at = go_to(sign_in(api.token()), "Start a run")
    at.selectbox[0].set_value("EV-0007").run()
    assert not api.desk.cases().open


def test_samples_are_off_with_a_real_model(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(DeskClient, "samples", lambda _: Samples(mode="live", events=[]))
    at = go_to(sign_in(api.token()), "Start a run")
    assert "Start" not in labels(at)
    assert "cost money" in shown(at)


@pytest.mark.parametrize("lines", [[], ["event: error", 'data: {"message": "the run failed"}']])
def test_a_sample_run_that_breaks_off_is_said_so(
    api: Api, monkeypatch: pytest.MonkeyPatch, lines: list[str]
) -> None:
    at = go_to(sign_in(api.token()), "Start a run")
    monkeypatch.setattr(httpx2.Response, "iter_lines", lambda _: iter(lines))
    at = click(at, "Start")
    assert not at.exception
    assert len(at.error) == 1


def test_the_evals_page_says_that_the_last_run_failed(api: Api) -> None:
    at = go_to(sign_in(api.token()), "Evals")
    assert not at.exception
    assert "This run failed: 96 of 99 right, 1 unsafe" in at.error[0].value
    assert "EV-0032" in shown(at)


def test_the_costs_page(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    at = go_to(sign_in(api.token()), "Costs")
    assert not at.exception
    heads = [h.value for h in at.subheader]
    assert any("39%" in h for h in heads) and any("35%" in h for h in heads)

    def nothing(_: DeskClient) -> None:
        raise NotFound("gone")

    monkeypatch.setattr(DeskClient, "costs", nothing)
    assert "nothing to show" in shown(at.run())


def test_a_failed_event_and_its_run_are_one_row(api: Api) -> None:
    api.triage("EV-0007")
    view = api.desk.view(RUN)
    assert view
    now = dt.datetime.now(dt.UTC)
    failed = PendingCase(event=EVENTS["EV-0007"], status="failed", received_at=now)
    broken = view.model_copy(update={"status": "unfinished"})
    [row] = rows_of(Cases(not_triaged=[failed], open=[broken], closed=[]))
    assert (row.status, row.thread_id) == ("failed", RUN)
    pending = failed.model_copy(update={"status": "pending"})
    [row] = rows_of(Cases(not_triaged=[pending], open=[broken], closed=[]))
    assert row.status == "unfinished"


def test_the_token_goes_to_the_api_only_and_not_through_a_proxy(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "")
    token = api.token()
    client = DeskClient(api.url, token)
    assert client.me().name == "Sam"
    assert token not in repr(vars(client))
    with pytest.raises(SignedOut):
        DeskClient(api.url, "a\nb")


def test_the_page_starts_with_safe_settings() -> None:
    args = arguments("127.0.0.1", 8501)
    for wanted in (
        "--server.enableXsrfProtection=true",
        "--browser.gatherUsageStats=false",
        "--browser.serverAddress=127.0.0.1",
        "--client.showErrorDetails=none",
    ):
        assert wanted in args


def test_the_container_of_the_page_gets_no_secret() -> None:
    compose = yaml.safe_load(Path(repo_root() / "docker-compose.yml").read_text(encoding="utf-8"))
    ui = compose["services"]["ui"]
    assert ui["environment"] == {"SHIPDESK_API_URL": "http://api:8000"}
    assert "volumes" not in ui and "env_file" not in ui
    assert ui["ports"] == ["127.0.0.1:8501:8501"]
    assert ui["networks"] == ["page"]
    others = {n for n, s in compose["services"].items() if "page" in s["networks"]}
    assert others == {"ui", "api"}
    assert ui["read_only"] and ui["init"] and ui["cap_drop"] == ["ALL"]
