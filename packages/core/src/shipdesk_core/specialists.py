"""Who knows what about which carrier. Every multi-agent build uses the same words and tools."""

from dataclasses import dataclass
from typing import Final

from anthropic.types import ToolParam

from shipdesk_core.prompts import TRIAGE_SYSTEM, read_prompt
from shipdesk_core.schemas import CarrierId, ExceptionEvent
from shipdesk_core.tools import TOOLS


@dataclass(frozen=True)
class Specialist:
    carrier: CarrierId
    system: str
    tools: tuple[ToolParam, ...]


def _specialist(carrier: CarrierId, prompt: str, *tool_names: str) -> Specialist:
    parts = [TRIAGE_SYSTEM, read_prompt("specialist.md"), read_prompt(f"{prompt}.md")]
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
    return f"Triage this exception event:\n{event.model_dump_json()}"
