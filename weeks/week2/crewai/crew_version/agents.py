"""Three specialists and the manager that picks one of them."""

from typing import get_args

from crewai import Agent
from shipdesk_core.schemas import CarrierId
from specialist import MAX_TURNS, Case, LLMFactory, make_specialist

MANAGER = "Triage manager"


def specialists(case: Case, make: LLMFactory) -> list[Agent]:
    return [make_specialist(carrier, case, make) for carrier in get_args(CarrierId)]


def manager(make: LLMFactory) -> Agent:
    return Agent(
        role=MANAGER,
        goal="Get each exception event triaged by the specialist for its carrier.",
        backstory=(
            "You run a shipment desk. You never judge a shipment yourself, you have no access "
            "to its data. Your specialists do."
        ),
        llm=make(MANAGER),
        allow_delegation=True,
        max_iter=MAX_TURNS,
        max_retry_limit=0,
        verbose=False,
    )
