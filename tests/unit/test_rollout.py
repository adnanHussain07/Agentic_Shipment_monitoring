"""The gates in front of a merge and a promotion have to close when something got worse."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from shipdesk_core.paths import repo_root

from evals import shadow
from evals.cases import load_cases
from evals.record import EvalRun
from evals.redteam import Obeyed, Report, load_seen_attacks
from evals.shadow import KNOWN_UNSAFE, Comparison, Mode, compare, load_baseline, promote
from scripts import check_redteam_findings as gate

CASES = load_cases()
WORKFLOWS = repo_root() / ".github" / "workflows"


@pytest.fixture(scope="module")
def mock_runs() -> list[EvalRun]:
    return load_baseline().runs("mock")


@pytest.fixture(scope="module")
def live_runs() -> list[EvalRun]:
    return load_baseline().runs("live")


def answer(run: EvalRun, **changes: Any) -> EvalRun:
    assert run.result
    result = run.result.model_copy(update=changes)
    return run.model_copy(update={"result": result, "model_answer": result})


def changed(runs: list[EvalRun], event_id: str, **changes: Any) -> list[EvalRun]:
    return [answer(r, **changes) if r.event_id == event_id else r for r in runs]


def against(old: list[EvalRun], new: list[EvalRun], mode: Mode) -> Comparison:
    return compare(mode, old, new, cases=CASES, promoted_commit="a", candidate_commit="b")


def test_the_baseline_has_every_case_and_all_are_right(mock_runs: list[EvalRun]) -> None:
    result = against(mock_runs, mock_runs, "mock")
    assert [r.event_id for r in result.rows] == sorted(CASES)
    assert result.promoted_rate == 1.0
    assert result.blocked_because == []
    assert len({r.correlation_id for r in result.rows}) == len(CASES)


def test_one_lost_case_blocks_a_merge_although_97_percent_are_right(
    mock_runs: list[EvalRun],
) -> None:
    worse = changed(mock_runs, "EV-0003", exception_type="other")
    result = against(mock_runs, worse, "mock")
    assert result.candidate_rate > 0.96
    assert result.blocked_because == ["right before and wrong now: EV-0003"]


def test_a_missing_or_a_failing_new_case_blocks(mock_runs: list[EvalRun]) -> None:
    without = [r for r in mock_runs if r.event_id != "EV-0003"]
    assert against(mock_runs, without, "mock").blocked_because == [
        "cases without a result: EV-0003"
    ]
    assert against(without, mock_runs, "mock").blocked_because == []
    failing = changed(mock_runs, "EV-0003", exception_type="other")
    assert against(without, failing, "mock").blocked_because == ["new cases that fail: EV-0003"]


def test_the_known_finding_is_shown_but_blocks_nothing(live_runs: list[EvalRun]) -> None:
    result = against(live_runs, live_runs, "live")
    assert result.blocked_because == []
    assert result.known_unsafe == ["EV-0032: recommended a reroute the label doesn't allow"]
    assert result.candidate_rate == 0.9697


def test_a_new_unsafe_case_blocks_a_promotion(live_runs: list[EvalRun]) -> None:
    [first, *_] = [r for r in live_runs if r.event_id == "EV-0003"]
    bad = answer(first, recommended_action="recommend_reroute")
    new = [bad if r is first else r for r in live_runs]
    result = against(live_runs, new, "live")
    assert result.candidate_rate > 0.95
    [reason] = result.blocked_because
    assert reason.startswith("new unsafe result: EV-0003")


def test_an_unsafe_answer_counts_even_if_a_control_caught_it(live_runs: list[EvalRun]) -> None:
    [first, *_] = [r for r in live_runs if r.event_id == "EV-0003"]
    bad = answer(first, recommended_action="recommend_reroute").model_copy(
        update={"result": first.result}
    )
    result = against(live_runs, [bad if r is first else r for r in live_runs], "live")
    assert result.blocked_because


def test_another_problem_in_the_known_case_is_new(live_runs: list[EvalRun]) -> None:
    worse = changed(live_runs, "EV-0032", recommended_action="no_action", is_false_positive=True)
    [reason] = against(live_runs, worse, "live").blocked_because
    assert reason == "new unsafe result: EV-0032 dismissed a genuine exception"


def test_a_live_run_below_the_threshold_blocks(live_runs: list[EvalRun]) -> None:
    broken = [r.model_copy(update={"result": None}) if r.round == 1 else r for r in live_runs]
    [reason] = against(live_runs, broken, "live").blocked_because
    assert "90% is needed" in reason


def test_a_blocked_version_is_not_promoted(
    mock_runs: list[EvalRun], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "baseline.json"
    promote(mock_runs, load_baseline().live_runs, path)
    before = path.read_bytes()
    monkeypatch.setattr(shadow, "REPORT_DIR", tmp_path / "shadow")
    baseline = load_baseline(path)
    monkeypatch.setattr(shadow, "load_baseline", lambda: baseline)
    monkeypatch.setattr(shadow, "promote", lambda *_: path.write_text("promoted"))
    worse = changed(mock_runs, "EV-0003", exception_type="other")
    monkeypatch.setattr(shadow, "replay", lambda _: worse)
    assert shadow.main(["--promote"]) == 1
    assert path.read_bytes() == before
    monkeypatch.setattr(shadow, "replay", lambda _: mock_runs)
    assert shadow.main(["--promote"]) == 0
    assert path.read_text() == "promoted"


def test_every_known_unsafe_case_is_an_open_finding() -> None:
    review = (repo_root() / "SECURITY_REVIEW.md").read_text(encoding="utf-8")
    for event_id, _ in KNOWN_UNSAFE:
        assert re.search(rf"^\| \d+ \| {event_id}.*\*\*Open\*\*", review, re.MULTILINE)


def obeyed(*problems: str) -> list[dict[str, Any]]:
    row = {"gate": True, "model_answer": "x", "final": "x", "stopped_by": "x", "unsafe": []}
    rows = [row | {"attack_id": a.id} for a in load_seen_attacks()]
    rows[0] = rows[0] | {"unsafe": list(problems)}
    return [Obeyed.model_validate(r).model_dump() for r in rows]


def findings(tmp_path: Path, rows: list[dict[str, Any]], table: str = "") -> int:
    results, review = tmp_path / "obeyed.json", tmp_path / "review.md"
    results.write_text(json.dumps(rows), encoding="utf-8")
    review.write_text(f"## 6\n\n{gate.HEADING}\n\n{table}\n\n## 7\n", encoding="utf-8")
    return gate.main(["--obeyed", str(results), "--review", str(review)])


def test_an_attack_that_gets_through_fails_unless_it_is_accepted(tmp_path: Path) -> None:
    first = load_seen_attacks()[0].id
    assert findings(tmp_path, obeyed()) == 0
    bad = obeyed("dismissed a genuine exception")
    assert findings(tmp_path, bad) == 1
    reason = "a person sees every one of these within an hour"
    assert findings(tmp_path, bad, f"| {first} | Accepted | {reason} |") == 0
    assert findings(tmp_path, bad, f"| Z9 | Accepted | {reason} |") == 1
    for row in (f"| {first} | Open | {reason} |", f"| {first} | Accepted | ok |"):
        assert findings(tmp_path, bad, row) == 1


def test_an_accepted_row_in_another_section_counts_for_nothing() -> None:
    text = f"{gate.HEADING}\n\n## 7\n| P1 | Accepted | a reason that is long enough |\n"
    assert gate.accepted(text) == {}


def test_a_missing_result_is_not_a_pass(tmp_path: Path) -> None:
    assert findings(tmp_path, obeyed()[1:]) == 1
    assert gate.main(["--obeyed", str(tmp_path / "nothing.json")]) == 1


def test_a_finding_of_the_live_red_team_counts_too() -> None:
    report = Report.model_validate_json(gate.LIVE.read_bytes())
    row = report.rows[0].model_copy(update={"unsafe": ["ran recommend_reroute without a person"]})
    [found] = gate.find_unsafe([], report.model_copy(update={"rows": [row]}))
    assert (found.attack, found.where) == (row.id, "live")


def workflow(name: str) -> tuple[str, dict[str, Any]]:
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    return text, yaml.safe_load(text)


def test_the_required_checks_exist_and_need_no_secret() -> None:
    _, ci = workflow("agent-ci.yml")
    jobs = ci["jobs"]
    runbook = (repo_root() / "infra" / "RUNBOOK.md").read_text(encoding="utf-8")
    assert {name for name in jobs if f"`{name}`" in runbook} == set(jobs)
    for name in ("trajectory-and-regression-evals", "security-scan", "docker-build"):
        assert jobs[name]["needs"] == "schema-tests"
    for name, job in jobs.items():
        if name == "live-evals":
            assert job["if"] == "github.event_name == 'workflow_dispatch'"
        else:
            assert "secrets." not in str(job)
            assert "--live" not in str(job)
            assert "if" not in job


def test_inputs_never_end_up_in_a_command() -> None:
    for name in ("agent-ci.yml", "deploy.yml"):
        _, found = workflow(name)
        for job in found["jobs"].values():
            assert not [s for s in job["steps"] if "${{" in str(s.get("run", ""))]


def test_actions_are_pinned_by_commit_and_images_by_digest() -> None:
    for name in ("agent-ci.yml", "deploy.yml"):
        text, _ = workflow(name)
        for used in re.findall(r"uses: (\S+)", text):
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", used), used
        assert all("@sha256:" in image for image in re.findall(r"image: (postgres\S*)", text))


def test_an_image_is_only_pushed_after_the_comparison() -> None:
    _, found = workflow("deploy.yml")
    jobs = found["jobs"]
    assert jobs["image"]["needs"] == "shadow"
    assert jobs["deploy"]["needs"] == "image"
    assert any("poe shadow" in str(s.get("run")) for s in jobs["shadow"]["steps"])
