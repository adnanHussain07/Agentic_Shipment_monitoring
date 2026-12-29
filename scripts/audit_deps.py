"""Checks every lockfile for known vulnerabilities. High and critical ones fail, also in CI."""

import datetime as dt
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import Field, TypeAdapter
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import Contract

EXCEPTIONS: Final = repo_root() / "scripts" / "audit_exceptions.json"
OSV: Final = "https://api.osv.dev/v1/vulns/"
LOCKFILES: Final = ("uv.lock", "package-lock.json")

Severity = Literal["low", "moderate", "high", "critical", "unknown"]
# note: a finding without a severity isn't harmless, nobody has rated it yet
FAILS: Final[frozenset[Severity]] = frozenset({"high", "critical", "unknown"})


class AuditFailed(RuntimeError):
    """The check itself didn't work. That is never the same as nothing found."""


class Finding(Contract):
    lockfile: str
    package: str
    ids: list[str] = Field(min_length=1)
    severity: Severity
    title: str


class Allowed(Contract):
    """Someone looked at it and accepts it for a while."""

    id: str = Field(min_length=1)
    reason: str = Field(min_length=20)
    expires: dt.date


def load_exceptions(path: Path = EXCEPTIONS) -> list[Allowed]:
    return TypeAdapter(list[Allowed]).validate_json(path.read_bytes())


def lockfiles() -> list[Path]:
    # note: asked from git, so a new project can't be forgotten here
    git = shutil.which("git")
    if git is None:
        raise AuditFailed("git is missing")
    listed = subprocess.run(  # noqa: S603
        [git, "ls-files"], cwd=repo_root(), capture_output=True, text=True, check=True
    )
    found = [repo_root() / f for f in listed.stdout.splitlines() if Path(f).name in LOCKFILES]
    if not found:
        raise AuditFailed("no lockfiles found")
    return found


def severity_of(vulnerability: str) -> Severity:
    if not re.fullmatch(r"[A-Za-z0-9-]+", vulnerability):
        return "unknown"
    try:
        with urllib.request.urlopen(OSV + vulnerability, timeout=30) as reply:  # noqa: S310
            rated = json.load(reply).get("database_specific", {}).get("severity", "")
    except (urllib.error.URLError, TimeoutError, ValueError):
        return "unknown"
    return _severity(rated)


def _severity(rated: object) -> Severity:
    match str(rated).lower():
        case "low" | "info":
            return "low"
        case "moderate" | "medium":
            return "moderate"
        case "high":
            return "high"
        case "critical":
            return "critical"
        case _:
            return "unknown"


def read_uv(
    lockfile: str, report: dict[str, Any], rate: Callable[[str], Severity]
) -> list[Finding]:
    if not report["summary"]["audited_packages"]:
        raise AuditFailed(f"{lockfile}: uv checked no packages")
    found = [
        Finding(
            lockfile=lockfile,
            package=f"{v['dependency']['name']} {v['dependency']['version']}",
            ids=list(dict.fromkeys([v["id"], *v.get("aliases", [])])),
            severity=rate(v["id"]),
            title=v.get("summary") or "no title",
        )
        for v in report["vulnerabilities"]
    ]
    # note: a package that was withdrawn or taken down, e.g. because it was malicious
    return found + [
        Finding(
            lockfile=lockfile,
            package=str(status.get("dependency", {}).get("name", "unknown package")),
            ids=["adverse-status"],
            severity="unknown",
            title=json.dumps(status)[:200],
        )
        for status in report["adverse_statuses"]
    ]


def read_npm(lockfile: str, report: dict[str, Any]) -> list[Finding]:
    if "vulnerabilities" not in report:
        raise AuditFailed(f"{lockfile}: npm gave no report")
    return [
        Finding(
            lockfile=lockfile,
            package=name,
            ids=[via["url"].rsplit("/", 1)[-1]],
            severity=_severity(via["severity"]),
            title=via["title"],
        )
        for name, package in report["vulnerabilities"].items()
        # note: a plain name only points to another entry of this list
        for via in package["via"]
        if isinstance(via, dict)
    ]


def audit(path: Path) -> list[Finding]:
    name = path.relative_to(repo_root()).as_posix()
    uv = path.name == "uv.lock"
    tool = shutil.which("uv" if uv else "npm")
    if tool is None:
        raise AuditFailed(f"{name}: {'uv' if uv else 'npm'} is missing")
    command = (
        [tool, "audit", "--locked", "--output-format", "json"]
        if uv
        else [tool, "audit", "--package-lock-only", "--json"]
    )
    done = subprocess.run(  # noqa: S603
        command, cwd=path.parent, capture_output=True, timeout=120, check=False
    )
    try:
        report = json.loads(done.stdout)
        return read_uv(name, report, severity_of) if uv else read_npm(name, report)
    except (ValueError, KeyError, TypeError) as exc:
        error = done.stderr.decode("utf-8", errors="replace")[-300:]
        raise AuditFailed(f"{name}: no readable report. {error}") from exc


def judge(
    findings: Sequence[Finding], allowed: Sequence[Allowed], today: dt.date
) -> tuple[list[str], bool]:
    lines, failed = [], False
    for f in findings:
        match = next((a for a in allowed if a.id in f.ids), None)
        note = ""
        if f.severity in FAILS:
            if match and today <= match.expires:
                note = f" [accepted until {match.expires}: {match.reason}]"
            else:
                failed = True
                note = f" [exception expired on {match.expires}]" if match else " [FAILS]"
        ids = ", ".join(f.ids)
        lines.append(f"{f.severity:8} {f.package} in {f.lockfile}: {f.title} ({ids}){note}")
    return lines, failed


def main() -> int:
    try:
        allowed, paths = load_exceptions(), lockfiles()
        with ThreadPoolExecutor() as pool:
            results = list(pool.map(audit, paths))
    except (AuditFailed, ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"the audit didn't work: {exc}", file=sys.stderr)
        return 2
    for path, found in zip(paths, results, strict=True):
        print(f"{path.relative_to(repo_root()).as_posix()}: {len(found)} known vulnerabilities")
    today = dt.datetime.now(dt.UTC).date()
    lines, failed = judge([f for found in results for f in found], allowed, today)
    print("\n".join(lines))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
