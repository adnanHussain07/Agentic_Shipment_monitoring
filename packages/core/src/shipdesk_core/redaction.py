"""Scrub personal data before anything is written to a trace or log."""

import re
from collections.abc import Mapping

from pydantic import JsonValue

REDACTED = "[REDACTED]"
_SENSITIVE_KEYS = frozenset({"customer_ref"})
_PATTERNS = (
    re.compile(r"\bCUST-\w+"),
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    # note: needs a "+", a leading 0 or the 3-3-4 shape, so dates and shipment IDs survive
    re.compile(r"\+\d[\d\s().-]{6,}\d"),
    re.compile(r"\b0\d{2,4}[\s-]\d{6,8}\b"),
    re.compile(r"(?<![\w-])\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b"),
)


def redact_text(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


def redact(value: JsonValue) -> JsonValue:
    """Walk any JSON-like value; the input is never changed."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {
            k: REDACTED if k.lower() in _SENSITIVE_KEYS else redact(v) for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value
