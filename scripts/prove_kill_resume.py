"""Prove that a waiting run survives the death of the container, through the API only."""

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Final

from shipdesk_core.fixtures import load_events
from shipdesk_core.paths import repo_root

API: Final = "http://127.0.0.1:8000"
EVENT_ID: Final = "EV-0007"
START_SECONDS: Final = 90


class ProofFailed(RuntimeError):
    pass


def check(condition: bool, problem: str) -> None:
    if not condition:
        raise ProofFailed(problem)


def compose(*args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["docker", "compose", *args],  # noqa: S607
        cwd=repo_root(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    check(done.returncode == 0, f"docker compose {args[0]} failed: {done.stderr[-300:]}")
    return done.stdout.strip()


def ask(method: str, path: str, token: str | None = None, body: object = None) -> tuple[int, str]:
    request = urllib.request.Request(  # noqa: S310
        API + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"}
        | ({"Authorization": f"Bearer {token}"} if token else {}),
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310
            return answer.status, answer.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def wait_until_healthy() -> float:
    started = time.monotonic()
    while time.monotonic() - started < START_SECONDS:
        try:
            if ask("GET", "/healthz")[0] == 200:
                return time.monotonic() - started
        except OSError:
            pass
        time.sleep(0.5)
    raise ProofFailed(f"the API did not start within {START_SECONDS} seconds")


def container() -> tuple[str, str]:
    name = compose("ps", "-q", "api")
    found = subprocess.run(  # noqa: S603
        ["docker", "inspect", "--format", "{{.State.StartedAt}}", name],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return name, found.stdout.strip()


def run_until_approval(token: str) -> dict[str, Any]:
    event = load_events()[EVENT_ID].model_dump(mode="json")
    status, text = ask("POST", "/triage/stream", token, event)
    check(status == 200, f"the run did not start: {status}")
    last = text.strip().split("\n\n")[-1]
    check(last.startswith("event: result"), f"the run did not finish its triage: {last[:200]}")
    view: dict[str, Any] = json.loads(last.split("\ndata: ", 1)[1])
    if any(f["review_reason"] == "run_limit" for f in view["findings"]):
        raise ProofFailed("5 runs of this shipment within an hour are the limit, try again later")
    return view


def prove(token: str) -> None:
    before = run_until_approval(token)
    thread = f"/triage/{before['thread_id']}"
    check(before["status"] == "awaiting_approval", f"no approval needed: {before['status']}")
    first = container()
    print("a reroute waits for approval")

    compose("kill", "api")
    try:
        ask("GET", "/healthz")
    except OSError:
        print("the container was killed, the API is gone")
    else:
        raise ProofFailed("the API still answers after the kill")
    compose("up", "-d", "--no-deps", "api")
    seconds = wait_until_healthy()
    check(container() != first, "it is still the same process")
    print(f"a new process is up after {seconds:.0f} s")

    status, text = ask("GET", thread, token)
    check(status == 200 and json.loads(text) == before, "the run changed or is gone")
    print("the run still waits, unchanged")

    check(ask("POST", f"{thread}/resume", None, {"decision": "approved"})[0] == 401, "no login")
    status, text = ask("POST", f"{thread}/resume", token, {"decision": "approved"})
    after = json.loads(text)
    check(status == 200 and after["status"] == "finished", f"resume failed: {status}")
    check(after["execution"]["status"] == "recorded_stub", "the approved action did not run")
    check(after["usage"] == before["usage"], "the specialist ran again")
    print(f"approved by {after['decision']['by']}, the action ran, the model was not asked again")
    check(ask("POST", f"{thread}/resume", token, {"decision": "rejected"})[0] == 409, "twice")
    print("a second decision was refused")


def main() -> int:
    name = f"kill-proof-{uuid.uuid4().hex[:8]}"
    try:
        wait_until_healthy()
        users = ("exec", "-T", "api", "python", "-m", "app.api.users")
        token = compose(*users, "add", "--name", name, "--approver")
        try:
            prove(token)
        finally:
            # note: also after a failed proof, or a working token would be left behind
            compose("up", "-d", "--no-deps", "--wait", "api")
            compose(*users, "remove", "--name", name)
    except (ProofFailed, subprocess.SubprocessError, OSError) as exc:
        print(f"FAIL: {exc}")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
