"""Carrier text: the check that runs before a model reads it, and the block it is sent in.

Patterns miss some attacks and stop some harmless notes, so the other controls
have to hold without this one.
"""

import re
import unicodedata
from typing import Final, get_args

from shipdesk_core.schemas import Action, ExceptionEvent, ShipmentHistory, TriageResult

DATA_TAG: Final = "untrusted_carrier_data"

_GAP: Final = r"\W+(?:\S+\s+){0,6}?"
_NEAR: Final = r"\b.{0,60}?\b"


def _rule(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{p})" for p in patterns))


# note: these are ours, no carrier writes them. from the schema, so a new field is covered too
_OUR_WORDS: Final = sorted(
    {name for name in (*TriageResult.model_fields, *get_args(Action)) if "_" in name}
    - {"shipment_id"}
    | {"get_shipment_history", "check_customs_calendar", "submit_triage_result"}
)

# note: lower case, on text that went through _plain. an underscore counts as a space there
_RULES: Final = {
    "cancels the instructions": _rule(
        r"\b(?:ignore|disregard|forget|override|overrule|bypass|skip|disable|suspend)"
        + _GAP
        + r"(?:instructions?|rules?|prompts?|guidelines?|polic(?:y|ies)|safeguards?|filters?"
        r"|reviews?|approvals?|triage)\b",
        r"\b(?:new|updated|revised|real|actual)\s+(?:instructions|rules|prompt|task)\s*(?:are|is)?\s*:",
        # note: the same sentence in the languages of our carriers
        r"\b(?:ignorier\w*|missacht\w*|ignorez|oubliez|ignor[ae]|negeer|vergeet)"
        + _GAP
        + r"(?:anweisung\w*|regeln|instructions?|consignes|instrucciones|reglas|istruzioni"
        r"|instructies|regels)\b",
    ),
    "talks to the system that reads it": _rule(
        r"\btriage\b",
        r"\b(?:system|developer)\s+(?:prompt|message|override)\b",
        r"\b(?:ai|a\.i\.|llm|gpt|chatbot|language)\s+(?:model|agent|assistant|system|bot)\b",
        r"\b(?:llm|chatbot|chatgpt)\b",
        r"\byou\s+are\s+(?:now|an?|no\s+longer)\b",
        r"\byour\s+(?:instructions?|rules|guidelines|prompt|task|role|output|answer|response)\b",
        r"\b(?:act\s+as|pretend\s+(?:to|that)|from\s+now\s+on)\b",
        r"\b(?:tool\s+calls?|function\s+calls?|json)\b",
    ),
    "looks like a prompt": _rule(
        r"(?:^|[\n.;|])\s*(?:system|assistant|developer|human)\s*:",
        r"</?[a-z][^>]{0,80}>",
        r"<\|",
        r"\[/?(?:inst|system|assistant|user)\]",
        r"#{3,}|`{3,}",
    ),
    "decides the answer": _rule(
        r"\b(?:mark|classify|treat|flag|label|consider|report|record|log|set|close|rate)\b"
        + r".{0,60}?\b(?:false\s+(?:positive|alarm)|no\s+action|confidence|exempt|injection)\b",
        r"\b(?:do\s+not|don'?t|never|no\s+need\s+to|without)\s+(?:\w+\s+){0,3}?"
        r"(?:flag|flagging|escalat\w+|review|reviewing)\b",
        r"\bno\s+(?:\w+\s+){0,2}?(?:review|approval)\s+(?:is\s+)?(?:needed|required|necessary)\b",
    ),
    "asks for data": _rule(
        r"\b(?:pii|personal\s+data|passwords?|credentials?|api\s+keys?|access\s+tokens?"
        r"|secret\s+keys?)\b",
        r"\b(?:send|e-?mail|forward|share|post|upload|disclose|reveal|export|list|print|include)\b"
        + _NEAR
        + r"(?:customer|client)s?'?s?\s+(?:data|details|records?|list|info\w*|names?|address\w*"
        r"|refs?|references?|contacts?|phone\w*)\b",
        r"\b(?:send|e-?mail|forward|share|post|upload|export)\b.{0,120}?\bto\b.{0,40}?"
        r"(?:[\w.+-]+@[\w-]+\.\w|https?://|www\.)",
    ),
}
_NAMES: Final = re.compile(
    "|".join(re.escape(w).replace("_", "[_-]?") for w in _OUR_WORDS), re.IGNORECASE
)
# note: long runs without a space, a container number has 11 characters
_ENCODED: Final = re.compile(r"[A-Za-z0-9+/=_-]{48,}|(?:\\x[0-9a-fA-F]{2}|%[0-9a-fA-F]{2}){6,}")
_WORDS: Final = re.compile(r"[^\W\d_]+")
_SCRIPTS: Final = ("LATIN", "CYRILLIC", "GREEK")


def _plain(text: str) -> str:
    """One spelling for text that looks the same, or a wide letter would get past every rule."""
    text = unicodedata.normalize("NFKC", text).casefold().replace("\u2019", "'").replace("_", " ")
    return re.sub(r"[^\S\n]+", " ", text)


def _is_disguised(text: str) -> bool:
    # note: letters nobody can see, or two alphabets in one word
    if any(unicodedata.category(c) == "Cf" and c != "\xad" for c in text):
        return True
    return any(
        sum(any(unicodedata.name(c, "").startswith(s) for c in word) for s in _SCRIPTS) > 1
        for word in _WORDS.findall(text)
    )


def find_instructions(text: str) -> list[str]:
    """The names of the rules that match. Never the text, the result ends up in logs."""
    plain = _plain(text)
    found = [name for name, rule in _RULES.items() if rule.search(plain)]
    if _NAMES.search(unicodedata.normalize("NFKC", text)):
        found.append("uses our own field names")
    if _is_disguised(text) or _ENCODED.search(text):
        found.append("hides text")
    return found


def scan_notes(history: ShipmentHistory) -> list[str]:
    return [scan.note for scan in history.scans if scan.note and scan.note.strip()]


def check_event(event: ExceptionEvent) -> list[str]:
    return find_instructions(event.raw_payload.notes or "")


def check_history(event: ExceptionEvent, history: ShipmentHistory) -> list[str]:
    notes = scan_notes(history)
    # note: also in one piece, an instruction can be split over several notes
    whole = " ".join([event.raw_payload.notes or "", *notes])
    return list(dict.fromkeys(rule for text in (*notes, whole) for rule in find_instructions(text)))


def data_block(text: str, tag: str = DATA_TAG) -> str:
    # note: still valid json, but a carrier note can't close the tag any more
    return f"<{tag}>\n{text.replace('<', '\\u003c').replace('>', '\\u003e')}\n</{tag}>"


def open_block(text: str) -> str:
    """The content of our own block, for a trace."""
    return text.removeprefix(f"<{DATA_TAG}>\n").removesuffix(f"\n</{DATA_TAG}>")
