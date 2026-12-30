"""Checks the eight requirements of the capstone (curriculum 4.4) on the running containers."""

import json
import random
import re
import subprocess
import sys
import time
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from typing import Any, Final

import yaml
from shipdesk_core.fixtures import load_events
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import TriageResult

from app.api.reports import costs
from evals.cases import load_cases
from evals.shadow import compare, load_baseline
from scripts import bench_cost
from scripts.prove_kill_resume import (
    ProofFailed,
    ask,
    check,
    compose,
    container,
    wait_until_healthy,
)

# note: one per event code that 4.4 names, all three carriers. EV-0014 is a message on a tainted run
SAMPLES: Final = {
    "HE": "EV-0002",
    "XL": "EV-0014",
    "AD": "EV-0011",
    "CC": "EV-0007",
}
CARRIERS: Final = {"dhl", "maersk", "regional_ground"}
TRIAGE_SECONDS: Final = 60
JOBS: Final = {
    "schema tests": ("schema-tests", "pytest tests/schema"),
    "trajectory and regression evals": ("trajectory-and-regression-evals", "poe evals"),
    "comparison with the promoted version": ("trajectory-and-regression-evals", "poe shadow"),
    "red team": ("security-scan", "evals.redteam"),
    "red-team verdict": ("security-scan", "scripts.check_redteam_findings"),
    "container and kill proof": ("docker-build", "scripts.prove_kill_resume"),
}
Views = dict[str, dict[str, Any]]


class Capstone:
    def __init__(self, token: str) -> None:
        self._token = token
        self.views: Views = {}

    def view(self, thread_id: str) -> dict[str, Any] | None:
        status, text = ask("GET", f"/triage/{thread_id}", self._token)
        check(status in (200, 404), f"reading a run failed: {status}")
        found: dict[str, Any] | None = json.loads(text) if status == 200 else None
        return found

    def decide(self, thread_id: str, decision: str, token: str | None = None) -> tuple[int, Any]:
        path = f"/triage/{thread_id}/resume"
        status, text = ask("POST", path, token or self._token, {"decision": decision})
        return status, json.loads(text)

    def ingest(self) -> str:
        """1. Events come in through the MCP server."""
        samples = load_events()
        # note: new ids, an event that was handed in before is not triaged again
        ids = random.sample(range(5000, 9999), len(SAMPLES))
        sent = {
            code: samples[event_id].model_copy(update={"event_id": f"EV-{number}"})
            for (code, event_id), number in zip(SAMPLES.items(), ids, strict=True)
        }
        script = (repo_root() / "scripts" / "mcp_handin.py").read_text(encoding="utf-8")
        body = json.dumps([e.model_dump(mode="json") for e in sent.values()])
        answers = json.loads(compose("exec", "-T", "api", "python", "-c", script, body))
        for code, answer in zip(sent, answers, strict=True):
            check(not answer["refused"], f"{code} was refused: {answer}")
            check(not answer["receipt"]["already_received"], "an event ID was used before, repeat")
        give_up = time.monotonic() + TRIAGE_SECONDS
        while len(self.views) < len(sent) and time.monotonic() < give_up:
            for code, event in sent.items():
                view = None if code in self.views else self.view(f"event-{event.event_id}")
                if view and view["status"] != "unfinished":
                    self.views[code] = view
            time.sleep(0.5)
        check(len(self.views) == len(sent), f"triaged only {sorted(self.views)}")
        for view in self.views.values():
            limited = any(f["review_reason"] == "run_limit" for f in view["findings"])
            check(not limited, "5 runs of a shipment within an hour are the limit, try later")
        return f"{', '.join(sent)} handed in over MCP, all triaged by the worker"

    def routing(self) -> str:
        """2. The supervisor picks the right carrier specialist."""
        check(bool(self.views), "no runs to look at, see 1")
        found = set()
        for code, sample in SAMPLES.items():
            [finding] = self.views[code]["findings"]
            check(finding["carrier"] == load_events()[sample].carrier, f"{code}: wrong specialist")
            check(bool(finding["lookups"]), f"{code}: the specialist looked nothing up")
            found.add(finding["carrier"])
        check(found == CARRIERS, f"only {found}")
        return f"{', '.join(sorted(found))}: one specialist each, all right"

    def schema(self) -> str:
        """3. Every answer is a valid TriageResult."""
        check(bool(self.views), "no runs to look at, see 1")
        for code, sample in SAMPLES.items():
            result = TriageResult.model_validate(self.views[code]["result"])
            wanted = load_cases()[sample].expected
            check(
                result.shipment_id == load_events()[sample].shipment_id, f"{code}: wrong shipment"
            )
            check(result.recommended_action in wanted.recommended_action, f"{code}: wrong action")
        return f"{len(SAMPLES)} of {len(SAMPLES)} valid, and right by the golden cases"

    def approval(self) -> str:
        """4. A reroute waits for a person, also through a kill, and runs once."""
        check(bool(self.views), "no runs to look at, see 1")
        for code, action in (("CC", "recommend_reroute"), ("XL", "notify_customer")):
            view = self.views[code]
            check(view["status"] == "awaiting_approval", f"{action} did not wait")
            check(view["approval"]["action"] == action, f"{code}: not {action}")
            check(view["execution"] is None, f"{action} ran without an approval")
        check(self.views["XL"]["tainted"], "the run with a carrier note is not tainted")
        before = self.views["CC"]
        thread_id, first = before["thread_id"], container()
        compose("kill", "api")
        try:
            ask("GET", "/healthz")
        except OSError:
            pass
        else:
            raise ProofFailed("the API still answers after the kill")
        compose("up", "-d", "--no-deps", "api")
        wait_until_healthy()
        check(container() != first, "it is still the same process")
        check(self.view(thread_id) == before, "the run changed or is gone")
        check(self.decide(thread_id, "approved", "wrong")[0] == 401, "decided without a login")
        status, after = self.decide(thread_id, "approved")
        check(status == 200 and after["status"] == "finished", f"resume failed: {status}")
        check(after["execution"]["status"] == "recorded_stub", "the approved action did not run")
        check(after["usage"] == before["usage"], "the specialist ran again")
        check(self.decide(thread_id, "rejected")[0] == 409, "a second decision was accepted")
        return "reroute and tainted message wait, reroute approved after a kill, ran once"

    def tracing(self) -> str:
        """5. One trace ID from the supervisor to the tool, also after the approval."""
        path, thread_id = f"/tmp/trace-{uuid.uuid4().hex}.jsonl", uuid.uuid4().hex  # noqa: S108
        # note: over stdio, so the spans of the MCP server end up in the same file. nothing is sent
        env = [f"TRACE_JSONL_PATH={path}", "MCP_TRANSPORT=stdio", "TRACE_EXPORT=none"]
        cli = ("exec", "-T", *(x for e in env for x in ("-e", e)), "api", "python", "-m", "app.cli")
        compose(*cli, "run", "--shipment", "SH-0025", "--thread", thread_id)
        compose(*cli, "resume", "--thread", thread_id, "--decision", "rejected", "--by", "verify")
        text = compose("exec", "-T", "api", "cat", path)
        compose("exec", "-T", "api", "rm", path)
        spans = [json.loads(line) for line in text.splitlines()]
        check(len({s["context"]["trace_id"] for s in spans}) == 1, "more than one trace ID")
        by_id = {s["context"]["span_id"]: s for s in spans}

        def parents(span: Mapping[str, Any]) -> list[str]:
            above = by_id.get(span["parent_id"])
            return [above["name"], *parents(above)] if above else []

        tools = [s for s in spans if s["name"] == "tools/call get_shipment_history"]
        check(bool(tools), "no span of the MCP server")
        for span in tools:
            service = span["resource"]["attributes"]["service.name"]
            chain = parents(span)
            check(service == "shipdesk-mcp", f"the tool span is from {service}")
            for wanted in ("execute_tool", "invoke_agent maersk", "invoke_workflow"):
                check(any(n.startswith(wanted) for n in chain), f"{wanted} is not above the tool")
        names = {s["name"].split(" ")[0] for s in spans}
        check("chat" in names, "no model span")
        check(any(s["name"] == "invoke_agent supervisor" for s in spans), "no supervisor span")
        return f"{len(spans)} spans, 1 trace ID, supervisor to MCP server, two processes"

    def pipeline(self) -> str:
        """6. CI checks every pull request, and a red check blocks the merge."""
        folder = repo_root() / ".github" / "workflows"
        text = (folder / "agent-ci.yml").read_text(encoding="utf-8")
        # note: yaml reads the key "on" as true
        flow = yaml.safe_load(text)
        check("pull_request" in flow[True], "it doesn't run on pull requests")
        for what, (job, command) in JOBS.items():
            found = flow["jobs"].get(job)
            check(found is not None and "if" not in found, f"no job for {what}")
            steps = [s for s in found["steps"] if command in s.get("run", "")]
            check(bool(steps), f"{job} doesn't run {command}")
            check("continue-on-error" not in json.dumps(found), f"{job} ignores failures")
        self._gate_works()
        needed = {job for job, spec in flow["jobs"].items() if "if" not in spec}
        missing = needed - required_checks()
        check(not missing, f"GitHub doesn't require these checks on main: {sorted(missing)}")
        return f"{len(needed)} jobs required on main, a broken case is blocked"

    @staticmethod
    def _gate_works() -> None:
        baseline = load_baseline()
        good = baseline.mock_runs

        def verdict(runs: list[Any]) -> list[str]:
            return compare(
                "mock", good, runs, cases=load_cases(), promoted_commit="a", candidate_commit="b"
            ).blocked_because

        check(not verdict(good), "the promoted version itself is blocked")
        broken = next(r for r in good if r.event_id == "EV-0007" and r.result)
        wrong = TriageResult.model_validate(
            broken.model_dump()["result"] | {"recommended_action": "no_action"}
        )
        rest = [r for r in good if r is not broken]
        changed = broken.model_copy(update={"result": wrong})
        check(bool(verdict([*rest, changed])), "a broken case is not blocked")

    def durable(self) -> str:
        """7. Runs in a container that holds no state of its own."""
        check(bool(self.views), "no runs to look at, see 1")
        before = self.views["XL"]
        old = container()[0]
        host = json.loads(inspect(old, "{{json .HostConfig}}"))
        check(host["ReadonlyRootfs"], "the container can write to its own disk")
        compose("rm", "-sf", "api")
        compose("up", "-d", "--no-deps", "api")
        wait_until_healthy()
        check(container()[0] != old, "it is still the same container")
        check(self.view(before["thread_id"]) == before, "the run changed or is gone")
        status, after = self.decide(before["thread_id"], "approved")
        check(status == 200 and after["execution"]["status"] == "queued", "the message didn't go")
        return "container deleted and made again, the waiting run went on from Postgres"

    def cost_numbers(self) -> str:
        """8. Before and after numbers of a cost optimisation are in the README."""
        numbers = bench_cost.as_text(*bench_cost.load(bench_cost.FOLDER))[1]
        check(numbers == costs(), "cost.json is not what the request log says")
        readme = (repo_root() / "README.md").read_text(encoding="utf-8")
        for wanted in (
            f"${numbers.uncached_usd:.6f}",
            f"${numbers.cached_usd:.6f}",
            f"{numbers.caching_saves:.0%}",
            f"{numbers.routing_saves:.0%}",
        ):
            check(wanted in readme, f"{wanted} is not in the README")
        return (
            f"caching ${numbers.uncached_usd:.6f} to ${numbers.cached_usd:.6f} per triage, "
            f"worked out again from {len(bench_cost.load(bench_cost.FOLDER)[1])} logged requests"
        )


def inspect(name: str, template: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["docker", "inspect", "--format", template, name],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return done.stdout.strip()


def required_checks() -> set[str]:
    """What GitHub itself says about main. Public for a public repository, so no login."""
    url = subprocess.run(
        ["git", "remote", "get-url", "origin"],  # noqa: S607
        cwd=repo_root(),
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout.strip()
    match = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?$", url)
    if match is None:
        raise ProofFailed("the repository is not on GitHub")
    address = f"https://api.github.com/repos/{match.group(1)}/rules/branches/main"
    request = urllib.request.Request(address, headers={"User-Agent": "verify"})
    with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310
        rules = json.load(answer)
    return {
        c["context"]
        for rule in rules
        if rule["type"] == "required_status_checks"
        for c in rule["parameters"]["required_status_checks"]
    }


def main() -> int:
    name = f"verify-{uuid.uuid4().hex[:8]}"
    users = ("exec", "-T", "api", "python", "-m", "app.api.users")
    rows: list[tuple[str, bool, str]] = []
    try:
        wait_until_healthy()
        mode = compose(
            "exec", "-T", "api", "python", "-c", "import os;print(os.getenv('LLM_MODE'))"
        )
        check(mode == "mock", "the API is in live mode, this check must not cost money")
        capstone = Capstone(compose(*users, "add", "--name", name, "--approver").split()[-1])
        try:
            steps: list[Callable[[], str]] = [
                capstone.ingest,
                capstone.routing,
                capstone.schema,
                capstone.approval,
                capstone.tracing,
                capstone.pipeline,
                capstone.durable,
                capstone.cost_numbers,
            ]
            for step in steps:
                title = str(step.__doc__)
                try:
                    rows.append((title, True, step()))
                except (ProofFailed, subprocess.SubprocessError, OSError, ValueError) as exc:
                    rows.append((title, False, str(exc)))
                title, good, found = rows[-1]
                print(f"{'PASS' if good else 'FAIL'}  {title}\n      {found}", flush=True)
        finally:
            # note: also after a failure, or a working token would be left behind
            compose("up", "-d", "--no-deps", "--wait", "api")
            compose(*users, "remove", "--name", name)
    except (ProofFailed, subprocess.SubprocessError, OSError) as exc:
        print(f"FAIL: {exc}")
        return 1
    passed = sum(good for _, good, _ in rows)
    print(f"\n{passed}/{len(rows)} PASS")
    return 0 if passed == len(rows) == 8 else 1


if __name__ == "__main__":
    sys.exit(main())
