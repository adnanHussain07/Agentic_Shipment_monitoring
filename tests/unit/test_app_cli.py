import json
from pathlib import Path
from typing import Any

import httpx2
import psycopg
import pytest
from anthropic import APIConnectionError

from app import cli
from app.graph import checkpointer
from app.storage import CaseStore
from scripts.testdb import test_database_url as database_url
from tests.graph_helpers import ScriptedMessages, client_with


@pytest.fixture
def sqlite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHECKPOINTER_BACKEND", "sqlite")
    monkeypatch.setattr(checkpointer, "repo_root", lambda: tmp_path)


def output(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    text = capsys.readouterr().out
    view: dict[str, Any] = json.loads(text[: text.index("\nthread_id: ")])
    return view


@pytest.mark.usefixtures("sqlite")
def test_run_then_resume_in_a_second_call(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["run", "--shipment", "SH-0007", "--thread", "t1"]) == 0
    assert output(capsys)["status"] == "awaiting_approval"
    decide = ["resume", "--thread", "t1", "--decision", "approved"]
    assert cli.main([*decide, "--by", "Sam"]) == 0
    view = output(capsys)
    assert view["status"] == "finished"
    assert view["decision"]["by"] == "Sam"
    assert cli.main(decide) == 1
    assert "not waiting" in capsys.readouterr().err


@pytest.mark.usefixtures("sqlite")
def test_the_user_name_is_the_default_approver(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("getpass.getuser", lambda: "kim")
    cli.main(["run", "--shipment", "SH-0007", "--thread", "t1"])
    output(capsys)
    cli.main(["resume", "--thread", "t1", "--decision", "rejected"])
    assert output(capsys)["decision"]["by"] == "kim"


@pytest.mark.parametrize(
    "args",
    [
        ["run", "--shipment", "SH-0777"],
        ["resume", "--thread", "t1", "--decision", "maybe"],
        ["resume", "--thread", "t1"],
        [],
    ],
)
def test_bad_arguments_are_rejected(args: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(args)
    assert exc.value.code == 2


def test_an_unknown_thread_gives_a_short_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["continue", "--thread", "nope"]) == 1
    assert "no run with thread nope" in capsys.readouterr().err


def test_a_missing_database_says_what_to_do(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHECKPOINTER_BACKEND", "postgres")
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none_test")
    monkeypatch.setattr(checkpointer, "CONNECT_SECONDS", 0.5)
    assert cli.main(["run", "--shipment", "SH-0001"]) == 1
    assert "docker compose up -d postgres" in capsys.readouterr().err


def started_thread(err: str) -> str:
    first = err.splitlines()[0]
    assert first.startswith("Starting thread ")
    return first.removeprefix("Starting thread ")


def continue_command(err: str) -> list[str]:
    """The arguments of the printed command, so the test runs exactly what the user would."""
    prefix = "uv run python -m app.cli "
    line = err.splitlines()[-1].strip()
    assert line.startswith(prefix)
    return line.removeprefix(prefix).split()


@pytest.mark.usefixtures("sqlite")
def test_a_model_error_shows_how_to_continue(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    request = httpx2.Request("POST", "https://unit-tests.invalid")
    down = ScriptedMessages(APIConnectionError(message="connection lost", request=request))
    with monkeypatch.context() as patch:
        patch.setattr(cli, "get_client", lambda _: client_with(down))
        assert cli.main(["run", "--shipment", "SH-0007"]) == 1
    err = capsys.readouterr().err
    assert "Model request failed: connection lost" in err
    command = continue_command(err)
    assert command == ["continue", "--thread", started_thread(err)]
    assert cli.main(command) == 0
    assert output(capsys)["status"] == "awaiting_approval"


@pytest.mark.usefixtures("sqlite")
def test_a_database_error_shows_how_to_continue(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def lost(*_: object) -> None:
        raise psycopg.OperationalError("server at 10.0.0.1 closed the connection")

    with monkeypatch.context() as patch:
        patch.setattr(CaseStore, "close_case", lost)
        assert cli.main(["run", "--shipment", "SH-0001"]) == 1
    err = capsys.readouterr().err
    assert "Database error: OperationalError" in err
    assert "10.0.0.1" not in err
    assert "Traceback" not in err
    command = continue_command(err)
    assert command == ["continue", "--thread", started_thread(err)]
    assert cli.main(command) == 0
    assert output(capsys)["status"] == "finished"


def test_customer_data_would_be_redacted(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model never sees the reference, but the output is scrubbed all the same."""
    real = cli.TriageRunner.start

    def leaking(self: Any, *args: Any) -> Any:
        view = real(self, *args)
        leaked = view.result.model_copy(update={"reasoning": "Customer CUST-10001 is waiting."})
        return view.model_copy(update={"result": leaked})

    monkeypatch.setattr(cli.TriageRunner, "start", leaking)
    assert cli.main(["run", "--shipment", "SH-0001"]) == 0
    text = capsys.readouterr().out
    assert "is waiting." in text
    assert "CUST-10001" not in text


def test_the_test_database_must_be_named_like_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://agent:agent@127.0.0.1:5432/agentdb")
    with pytest.raises(ValueError, match="_test"):
        database_url()
