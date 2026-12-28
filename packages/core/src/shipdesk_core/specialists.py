"""Who knows what about which carrier. Every multi-agent build uses the same words and tools."""

import hashlib
from dataclasses import dataclass
from typing import Final

from anthropic.types import ToolParam

from shipdesk_core.prompts import ACTION_RULES, TRIAGE_SYSTEM, read_prompt
from shipdesk_core.schemas import CarrierId, ExceptionEvent
from shipdesk_core.tools import TOOLS
from shipdesk_core.untrusted import data_block


@dataclass(frozen=True)
class Specialist:
    carrier: CarrierId
    system: str
    tools: tuple[ToolParam, ...]
    # note: thinking counts towards this limit, so a small one can cut the answer off
    max_tokens: int = 16_000

    @property
    def version(self) -> str:
        """Changes with the prompt, so a trace shows which wording was running."""
        return hashlib.sha256(self.system.encode()).hexdigest()[:8]


def _specialist(carrier: CarrierId, prompt: str, *tool_names: str) -> Specialist:
    own = read_prompt(f"{prompt}.md")
    parts = [TRIAGE_SYSTEM, read_prompt("specialist.md"), ACTION_RULES, own]
    return Specialist(
        carrier=carrier,
        system="\n\n".join(parts),
        tools=tuple(tool for tool in TOOLS if tool["name"] in tool_names),
    )


SPECIALISTS: Final[dict[CarrierId, Specialist]] = {
    "dhl": _specialist("dhl", "dhl", "get_shipment_history", "check_customs_calendar"),
    "maersk": _specialist("maersk", "maersk", "get_shipment_history", "check_customs_calendar"),
    # note: road inside the EU, there is no customs to check
    "regional_ground": _specialist("regional_ground", "regional", "get_shipment_history"),
}


def event_prompt(event: ExceptionEvent) -> str:
    return f"Triage this exception event:\n{data_block(event.model_dump_json())}"
