"""What fails the dependency check. The real one asks the internet, so it runs as its own CI job."""

import datetime as dt
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from scripts import audit_deps
from scripts.audit_deps import (
    Allowed,
    AuditFailed,
    Finding,
    judge,
    load_exceptions,
    read_npm,
    read_uv,
)

TODAY = dt.date(2026, 12, 29)
UV: dict[str, Any] = {
    "summary": {"audited_packages": 7},
    "vulnerabilities": [
        {
            "dependency": {"name": "jinja2", "version": "2.10"},
            "id": "GHSA-462w-v97r-4m45",
            "aliases": ["CVE-2019-10906"],
            "summary": "Sandbox escape",
        }
    ],
    "adverse_statuses": [],
}
NPM: dict[str, Any] = {
    "vulnerabilities": {
        "minimist": {
            "via": [
                {"url": "https://x/GHSA-vh95", "severity": "moderate", "title": "a"},
                {"url": "https://x/GHSA-xvch", "severity": "critical", "title": "b"},
            ]
        },
        "parent": {"via": ["minimist"]},
    }
}


def finding(severity: Any) -> Finding:
    return Finding(lockfile="uv.lock", package="p 1", ids=["GHSA-1"], severity=severity, title="t")


def allowed(expires: dt.date, name: str = "GHSA-1") -> Allowed:
    return Allowed(id=name, reason="Only used in a test, never with outside input", expires=expires)


def test_both_reports_are_read() -> None:
    (python,) = read_uv("uv.lock", UV, lambda _: "high")
    assert (python.package, python.severity) == ("jinja2 2.10", "high")
    assert python.ids == ["GHSA-462w-v97r-4m45", "CVE-2019-10906"]
    assert [(f.ids, f.severity) for f in read_npm("package-lock.json", NPM)] == [
        (["GHSA-vh95"], "moderate"),
        (["GHSA-xvch"], "critical"),
    ]


def test_a_withdrawn_package_fails() -> None:
    report = UV | {"vulnerabilities": [], "adverse_statuses": [{"dependency": {"name": "bad"}}]}
    assert judge(read_uv("uv.lock", report, lambda _: "low"), [], TODAY)[1]


@pytest.mark.parametrize(
    ("severity", "fails"),
    [("low", False), ("moderate", False), ("high", True), ("critical", True), ("unknown", True)],
)
def test_only_serious_findings_fail(severity: str, fails: bool) -> None:
    lines, failed = judge([finding(severity)], [], TODAY)
    assert failed is fails
    assert "GHSA-1" in lines[0]


@pytest.mark.parametrize(
    ("exception", "fails"),
    [
        (allowed(TODAY), False),
        (allowed(TODAY - dt.timedelta(days=1)), True),
        (allowed(TODAY, "GHSA-2"), True),
    ],
)
def test_an_exception_only_counts_until_it_expires(exception: Allowed, fails: bool) -> None:
    assert judge([finding("high")], [exception], TODAY)[1] is fails


@pytest.mark.parametrize("missing", ["reason", "expires"])
def test_an_exception_needs_a_reason_and_a_date(missing: str, tmp_path: Path) -> None:
    entry = json.loads(allowed(TODAY).model_dump_json())
    del entry[missing]
    path = tmp_path / "e.json"
    path.write_text(json.dumps([entry]), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_exceptions(path)


def test_the_committed_exceptions_are_valid() -> None:
    load_exceptions()


def test_every_lockfile_of_the_repository_is_checked() -> None:
    names = {p.relative_to(audit_deps.repo_root()).as_posix() for p in audit_deps.lockfiles()}
    assert names == {
        "uv.lock",
        "weeks/week2/crewai/uv.lock",
        "evals/promptfoo/package-lock.json",
        "weeks/week1/raw_loop/ts/package-lock.json",
    }


@pytest.mark.parametrize("output", [b"", b"{}", b"no network"])
def test_a_check_that_did_not_work_is_not_a_pass(
    output: bytes, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = audit_deps.repo_root()
    monkeypatch.setattr(audit_deps, "lockfiles", lambda: [root / "uv.lock"])
    done = subprocess.CompletedProcess([], 1, stdout=output, stderr=b"offline")
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: done)
    assert audit_deps.main() == 2
    assert "didn't work" in capsys.readouterr().err


def test_nothing_checked_is_not_a_pass() -> None:
    with pytest.raises(AuditFailed):
        read_uv("uv.lock", UV | {"summary": {"audited_packages": 0}}, lambda _: "low")
