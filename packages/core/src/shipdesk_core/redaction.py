"""Scrub personal data before anything is written to a trace or log."""

import re
from collections.abc import Mapping

from pydantic import JsonValue

REDACTED = "[REDACTED]"
_SENSITIVE_KEYS = frozenset({"customer_ref", "authorization", "api_key", "client_secret"})
# note: freeform text from carriers, and the text of a message to a customer
_FREEFORM_KEYS = frozenset({"note", "notes", "message"})
_CODE = re.compile(r"[\w:.+-]{0,64}")
_PATTERNS = (
    # note: keys and tokens first, or a phone pattern could eat a part of one
    re.compile(r"\b(?:sk|pk)-[\w-]{8,}"),
    re.compile(r"\beyJ[\w-]+\.[\w-]+(?:\.[\w-]*)?"),
    re.compile(r"(?i)\bbearer\s+[\w.~+/=-]{8,}"),
    re.compile(r"(?<=://)[^\s/:@]*:[^\s/@]+(?=@)"),
    re.compile(r"\bCUST-\w+"),
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    # note: needs a "+", a leading 0 or the 3-3-4 shape, so dates and shipment IDs survive
    re.compile(r"\+\d[\d\s().-]{6,}\d"),
    re.compile(r"\b0\d{2,4}[\s-]\d{6,8}\b"),
    re.compile(r"(?<![\w-])0\d{2,4}(?:[\s-]\d{2,4}){2,3}(?![\w-])"),
    re.compile(r"(?<![\w-])(?:1[\s.-])?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b"),
    # note: bare digits only in phone shapes, so unix times and longer tracking numbers survive
    re.compile(r"(?<![\w.-])(?:0\d{9,10}|[2-9]\d{9})(?![\w-])"),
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
            redact_text(k): REDACTED if k.lower() in _SENSITIVE_KEYS else redact(v)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    return value


def hide_notes(value: JsonValue) -> JsonValue:
    """Drop carrier text from a tool result, whatever it says."""
    if isinstance(value, Mapping):
        return {
            k: REDACTED if k.lower() in ("note", "notes") and v else hide_notes(v)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [hide_notes(v) for v in value]
    return value


def codes_only(value: JsonValue) -> JsonValue:
    """Keep IDs, dates and codes, hide prose. For text that may quote a carrier."""
    if isinstance(value, str):
        return value if _CODE.fullmatch(value) else REDACTED
    if isinstance(value, Mapping):
        return {
            str(codes_only(k)): REDACTED if k.lower() in _FREEFORM_KEYS and v else codes_only(v)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [codes_only(v) for v in value]
    return value
