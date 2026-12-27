"""The safety rules. Plain code, so no model answer can talk its way around them."""

from typing import Final

from shipdesk_core.schemas import Action, CustomsCheck, ShipmentHistory, ToolError, TriageResult

EXECUTABLE: Final[frozenset[Action]] = frozenset(
    {"recommend_reroute", "notify_customer", "escalate_carrier"}
)


def has_text(note: str | None) -> bool:
    return bool(note and note.strip())


def is_untrusted(outcome: ShipmentHistory | CustomsCheck | ToolError) -> bool:
    """Scan notes come from carriers. The customs calendar is our own data."""
    return isinstance(outcome, ShipmentHistory) and any(has_text(s.note) for s in outcome.scans)


def apply_injection_gate(result: TriageResult) -> TriageResult:
    if not result.injection_suspected or result.recommended_action == "needs_human_review":
        return result
    reason = f"injection_suspected is set, so {result.recommended_action} was not allowed"
    return result.model_copy(
        update={
            "recommended_action": "needs_human_review",
            "evidence": [*result.evidence, reason],
        }
    )


def approval_required(result: TriageResult, *, tainted: bool) -> bool:
    if result.recommended_action == "recommend_reroute":
        return True
    return result.recommended_action == "notify_customer" and tainted
