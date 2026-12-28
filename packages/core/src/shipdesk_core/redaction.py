"""Scrub personal data before anything is written to a trace or log."""

import re
from collections.abc import Mapping
from typing import Any, Final, get_args

from pydantic import JsonValue

from shipdesk_core.schemas import Action, CarrierId, EdiCode, ExceptionType

REDACTED = "[REDACTED]"
_SENSITIVE_KEYS = frozenset({"customer_ref", "authorization", "api_key", "client_secret"})
# note: carrier text, a message to a customer, and error texts, which can repeat the input
_FREEFORM_KEYS = frozenset({"note", "notes", "message"})


def _one_of(literal: Any) -> str:
    return "|".join(map(re.escape, get_args(literal)))


_DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
# note: what a field has to look like to be shown. anything else could be text
_SHAPES: Final = {
    key: re.compile(shape)
    for key, shape in {
        "shipment_id": r"SH-[0-9]{4}",
        "event_id": r"EV-[0-9]{4}",
        "request_id": r"[0-9a-f]{32}",
        "country_code": r"[A-Z]{2}",
        "date": _DATE,
        "occurred_at": _DATE + r"T[0-9:.]{5,15}(?:Z|[+-][0-9]{2}:?[0-9]{2})",
        "carrier": _one_of(CarrierId),
        "event_code": _one_of(EdiCode),
        "exception_type": _one_of(ExceptionType),
        "recommended_action": _one_of(Action),
    }.items()
}
_FLAGS: Final = frozenset({"is_false_positive", "is_downstream_effect", "injection_suspected"})
_TEXTS: Final = _FREEFORM_KEYS | {"reasoning", "evidence"}
_GROUPS: Final = frozenset({"event", "raw_payload"})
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


def hide_text(value: JsonValue) -> JsonValue:
    """Drop freeform text from a tool result, whatever it says."""
    if isinstance(value, Mapping):
        return {
            k: REDACTED if k.lower() in _FREEFORM_KEYS and v else hide_text(v)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [hide_text(v) for v in value]
    return value


def _field(key: str, value: JsonValue) -> JsonValue:
    if value is None:
        return None
    if key in _GROUPS:
        return known_fields(value)
    if key in _FLAGS and isinstance(value, bool):
        return value
    if key == "confidence" and isinstance(value, int | float) and 0 <= value <= 1:
        return value
    shape = _SHAPES.get(key)
    if shape and isinstance(value, str) and shape.fullmatch(value):
        return value
    return REDACTED


def known_fields(value: JsonValue) -> JsonValue:
    """For input a model wrote: show IDs, dates, codes and flags, hide everything else.

    A list of what is allowed, because one word of a note looks just like a code.
    """
    if not isinstance(value, Mapping):
        return REDACTED
    known = _SHAPES.keys() | _FLAGS | _TEXTS | _GROUPS | {"confidence"}
    # note: the name of an unknown field is made up by the model too
    return {k if k in known else REDACTED: _field(k, v) for k, v in value.items()}
