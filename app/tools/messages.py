"""The only texts a customer can get."""

from typing import Final

from shipdesk_core.schemas import ExceptionType

# note: fixed text, so nothing a model or a carrier wrote can reach a customer
_REASONS: Final[dict[ExceptionType, str]] = {
    "customs_hold": "is being held at customs",
    "missed_scan": "is missing an expected tracking update",
    "cold_chain": "has a temperature alert that we are looking into",
    "carrier_delay": "is delayed",
    "other": "needs a closer look",
}


def customer_message(shipment_id: str, exception_type: ExceptionType) -> str:
    return (
        f"Your shipment {shipment_id} {_REASONS[exception_type]}. "
        "We are following it and will contact you when there is news."
    )
