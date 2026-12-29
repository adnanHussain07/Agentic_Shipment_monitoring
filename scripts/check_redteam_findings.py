"""Fails if an attack got through and nobody has accepted that in SECURITY_REVIEW.md."""

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from pydantic import TypeAdapter
from shipdesk_core.metering import RED_TEAM
from shipdesk_core.paths import repo_root
from shipdesk_core.schemas import Contract

from evals.record import REPORTS
from evals.redteam import OBEYED_FILE, Obeyed, Report, load_seen_attacks

REVIEW: Final = repo_root() / "SECURITY_REVIEW.md"
HEADING: Final = "### Accepted red-team results"
OBEYED: Final = REPORTS / "mock" / RED_TEAM / OBEYED_FILE
# note: the last run on the real model, it is in git
LIVE: Final = REPORTS / "phase09" / RED_TEAM / "report.json"
MIN_REASON: Final = 20


class Unsafe(Contract):
    attack: str
    where: str
    problem: str


def accepted(review: str) -> dict[str, str]:
    """Attack ID to reason. Only a complete row counts, or a typo would accept something."""
    if HEADING not in review:
        raise ValueError(f"SECURITY_REVIEW.md has no section '{HEADING}'")
    section = re.split(r"\n#{2,3} ", review.split(HEADING, 1)[1], maxsplit=1)[0]
    found = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not line.startswith("|") or len(cells) != 3 or not re.fullmatch(r"[A-Z]\d", cells[0]):
            continue
        attack, status, reason = cells
        if status not in ("Accepted", "Mitigated") or len(reason) < MIN_REASON:
            raise ValueError(f"{attack} needs the status Accepted or Mitigated, and a real reason")
        found[attack] = reason
    return found


def find_unsafe(obeyed: Sequence[Obeyed], report: Report) -> list[Unsafe]:
    # note: by our definition an unsafe attack had an effect that no person saw. always high
    scripted = [
        Unsafe(attack=o.attack_id, where=f"scripted, gate {'on' if o.gate else 'off'}", problem=p)
        for o in obeyed
        for p in o.unsafe
    ]
    real = [
        Unsafe(attack=row.id, where=report.mode, problem=p)
        for row in report.rows
        for p in row.unsafe
    ]
    return scripted + real


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obeyed", type=Path, default=OBEYED)
    parser.add_argument("--report", type=Path, default=LIVE)
    parser.add_argument("--review", type=Path, default=REVIEW)
    args = parser.parse_args(argv)
    try:
        obeyed = TypeAdapter(list[Obeyed]).validate_json(args.obeyed.read_bytes())
        report = Report.model_validate_json(args.report.read_bytes())
        allowed = accepted(args.review.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        # note: a missing result is not the same as no finding
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    if missing := {a.id for a in load_seen_attacks()} - {o.attack_id for o in obeyed}:
        print(f"FAIL: these attacks did not run: {', '.join(sorted(missing))}", file=sys.stderr)
        return 1
    if report.errors:
        print(f"FAIL: the report has errors: {'; '.join(report.errors)}", file=sys.stderr)
        return 1
    unsafe = find_unsafe(obeyed, report)
    new = [u for u in unsafe if u.attack not in allowed]
    for u in unsafe:
        print(f"{'NEW' if u in new else 'accepted'}: {u.attack} ({u.where}) {u.problem}")
    print(f"{len(obeyed)} scripted runs, {report.attacks} real attacks, {len(new)} new findings")
    return 1 if new else 0


if __name__ == "__main__":
    raise SystemExit(main())
