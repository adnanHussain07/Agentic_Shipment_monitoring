from typing import get_args

import pytest
from shipdesk_core.prompts import TRIAGE_RULES
from shipdesk_core.schemas import EdiCode

from weeks.week1.raw_loop.python.agent import SYSTEM
from weeks.week1.sdk_agent.triage_agent import SYSTEM_PROMPT
from weeks.week1.structured.evidence import FINAL_SYSTEM


@pytest.mark.parametrize("code", get_args(EdiCode))
def test_the_legend_explains_every_code(code: str) -> None:
    assert f"- {code}: " in TRIAGE_RULES


def test_the_model_reads_the_deadline_instead_of_calculating_it() -> None:
    assert "sla_deadline" in TRIAGE_RULES
    assert "Do not work out the deadline yourself" in TRIAGE_RULES


@pytest.mark.parametrize("prompt", [SYSTEM, SYSTEM_PROMPT, FINAL_SYSTEM])
def test_every_week1_build_uses_the_shared_rules(prompt: str) -> None:
    assert TRIAGE_RULES in prompt
