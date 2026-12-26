"""Prompt text every build shares, kept in files so the TypeScript loop reads the same words."""

from importlib.resources import files
from typing import Final


def _read(name: str) -> str:
    return files(__name__).joinpath(name).read_text(encoding="utf-8").strip()


TRIAGE_TASK: Final = _read("triage_task.md")
# note: the clock, the untrusted text rule and the code legend. the task text differs per build
TRIAGE_RULES: Final = _read("triage_rules.md")
TRIAGE_SYSTEM: Final = f"{TRIAGE_TASK}\n\n{TRIAGE_RULES}"
