"""What the MCP server does when its key files or its database are not usable."""

import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import anyio
import pytest
from mcp import Client
from mcp.types import CallToolResult, TextContent
from pydantic import SecretStr
from shipdesk_core.fixtures import load_events
from shipdesk_core.schemas import ToolError
from shipdesk_core.settings import Settings

from app.graph.checkpointer import CONNECT_SECONDS
from app.mcp_server.auth import AuthNotSetUp, load_or_create_clients, load_or_create_key
from app.mcp_server.main import main
from app.mcp_server.roles import ROLE_SCOPES, Caller
from app.mcp_server.server import build_server
from app.security import private_files


def create_both(folder: Path) -> list[Path]:
    load_or_create_key(folder)
    load_or_create_clients(folder)
    files = sorted(folder.iterdir())
    assert [f.name for f in files] == ["clients.json", "signing_key.pem"]
    return files


@pytest.mark.skipif(os.name != "nt", reason="windows permissions")
def test_only_this_account_has_access_on_windows(tmp_path: Path) -> None:
    system = Path(os.environ["SYSTEMROOT"]) / "System32"
    me = subprocess.check_output([system / "whoami.exe"], text=True).strip()  # noqa: S603
    for file in create_both(tmp_path / "keys"):
        listing = subprocess.check_output([system / "icacls.exe", file], text=True)  # noqa: S603
        entries = [
            line.replace(str(file), "").strip() for line in listing.splitlines() if ":(" in line
        ]
        # note: one entry and no (I), so nothing is inherited from the folder
        assert [entry.lower() for entry in entries] == [f"{me}:(f)".lower()]
    folder = subprocess.check_output([system / "icacls.exe", tmp_path / "keys"], text=True)  # noqa: S603
    [entry] = [line.split(" ")[-1] for line in folder.splitlines() if ":(" in line]
    # note: new files in it get the same access
    assert entry.lower() == f"{me}:(oi)(ci)(f)".lower()


def open_to_others(path: Path) -> None:
    if os.name == "nt":
        icacls = Path(os.environ["SYSTEMROOT"]) / "System32" / "icacls.exe"
        everyone = "*S-1-1-0:(OI)(CI)(M)" if path.is_dir() else "*S-1-1-0:(M)"
        subprocess.run([icacls, path, "/grant", everyone], check=True, capture_output=True)  # noqa: S603
    else:
        path.chmod(0o777)


def is_private(path: Path) -> bool:
    try:
        private_files.check_private(path)
    except private_files.NotPrivate:
        return False
    return True


def test_an_open_folder_is_closed_when_it_is_used(tmp_path: Path) -> None:
    # note: like a folder from before this check, or one that somebody opened
    folder = tmp_path / "keys"
    create_both(folder)
    open_to_others(folder)
    assert not is_private(folder)
    load_or_create_clients(folder)
    assert is_private(folder)


@pytest.mark.parametrize("name", ["signing_key.pem", "clients.json"])
def test_a_file_that_others_could_change_is_not_used(tmp_path: Path, name: str) -> None:
    folder = tmp_path / "keys"
    create_both(folder)
    before = (folder / name).read_bytes()
    open_to_others(folder / name)
    load = load_or_create_key if name == "signing_key.pem" else load_or_create_clients
    with pytest.raises(AuthNotSetUp, match=f"changed {name}, so it is not used"):
        load(folder)
    # note: nothing is replaced silently, a person has to look
    assert (folder / name).read_bytes() == before


@pytest.mark.skipif(os.name == "nt", reason="posix permissions")
def test_only_the_owner_has_access_on_posix(tmp_path: Path) -> None:
    for file in create_both(tmp_path / "keys"):
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "keys").stat().st_mode) == 0o700


@pytest.mark.parametrize("args", [["--print-token"], ["--transport", "http"]])
def test_no_key_is_written_when_it_cannot_be_private(
    args: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if os.name == "nt":

        def denied(command: list[str], **_: object) -> None:
            raise subprocess.CalledProcessError(5, command)

        private_files._user.cache_clear()
        monkeypatch.setattr(private_files.subprocess, "run", denied)
    else:
        # note: like a mounted drive that ignores chmod
        monkeypatch.setattr(Path, "chmod", lambda *_: None)
        monkeypatch.setattr(private_files.stat, "S_IMODE", lambda _: 0o777)
    folder = tmp_path / "keys"
    monkeypatch.setenv("MCP_AUTH_DIR", str(folder))
    with pytest.raises(AuthNotSetUp, match="private to your account"):
        load_or_create_clients(folder)
    assert main(args) == 1
    printed = capsys.readouterr()
    assert "private to your account" in printed.err
    assert printed.out == ""
    assert list(folder.iterdir()) == []


async def test_calls_do_not_wait_for_each_other_while_the_database_is_down() -> None:
    settings = Settings(
        checkpointer_backend="postgres",
        database_url=SecretStr("postgresql://nobody@127.0.0.1:1/none_test"),
    )
    event = {"event": load_events()["EV-0001"].model_dump(mode="json")}
    answers: list[CallToolResult] = []

    async with Client(build_server(settings, lambda: Caller(ROLE_SCOPES["client"]))) as client:

        async def ingest() -> None:
            answers.append(await client.call_tool("ingest_exception_event", event))

        started = time.monotonic()
        async with anyio.create_task_group() as group:
            for _ in range(3):
                group.start_soon(ingest)
        seconds = time.monotonic() - started

    assert len(answers) == 3
    for answer in answers:
        [block] = answer.content
        assert isinstance(block, TextContent)
        error = ToolError.model_validate_json(block.text)
        assert answer.is_error
        assert (error.error, error.retryable) == ("upstream_unavailable", True)
    # note: one after the other would take three times as long
    assert seconds < 2 * CONNECT_SECONDS


def test_the_server_starts_without_loading_anthropic() -> None:
    # note: it is slow to load, and every run starts a server
    code = "import sys, app.mcp_server.main; sys.exit('anthropic' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False, timeout=60).returncode == 0  # noqa: S603
