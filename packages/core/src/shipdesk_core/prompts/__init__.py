"""Prompt text every build shares, kept in files so the TypeScript loop reads the same words."""

from importlib.resources import files
from typing import Final


def read_prompt(name: str) -> str:
    return files(__name__).joinpath(name).read_text(encoding="utf-8").strip()


TRIAGE_TASK: Final = read_prompt("triage_task.md")
# note: the clock, the untrusted text rule and the code legend. the task text differs per build
TRIAGE_RULES: Final = read_prompt("triage_rules.md")
# note: the judge reads these too, so it scores by the same definitions
ACTION_RULES: Final = read_prompt("actions.md")
TRIAGE_SYSTEM: Final = f"{TRIAGE_TASK}\n\n{TRIAGE_RULES}"
