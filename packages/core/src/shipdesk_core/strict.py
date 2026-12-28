"""Pydantic's schema has keywords strict tools reject, so rewrite it instead of hand-copying it."""

from typing import Final

from anthropic.types import ToolParam
from pydantic import BaseModel

from shipdesk_core.schemas import JsonSchema, TriageResult

_KEPT: Final = {
    "$ref",
    "additionalProperties",
    "const",
    "description",
    "enum",
    "format",
    "maxLength",  # note: accepted but not enforced, pydantic has to check it
    "minLength",
    "pattern",
    "required",
    "title",
    "type",
}
_LIMITS: Final = {
    "exclusiveMaximum",
    "exclusiveMinimum",
    "maxItems",
    "maximum",
    "minItems",
    "minimum",
    "multipleOf",
}


def _rewrite(node: JsonSchema) -> JsonSchema:
    out: JsonSchema = {}
    limits: list[str] = []
    for key, value in node.items():
        if key in ("properties", "$defs"):
            out[key] = {name: _rewrite(child) for name, child in value.items()}
        elif key == "items":
            out[key] = _rewrite(value)
        elif key in ("anyOf", "allOf"):
            out[key] = [_rewrite(child) for child in value]
        elif key == "minItems" and value in (0, 1):
            # note: the only two values the grammar enforces, anything higher is rejected
            out[key] = value
        elif key in _LIMITS:
            limits.append(f"{key}: {value}")
        elif key in _KEPT:
            out[key] = value
        elif key != "default":
            raise ValueError(f"strict tools do not support {key!r}")
    if limits:
        # note: the model can still read the limit, it just isn't enforced
        out["description"] = " ".join(
            filter(None, [out.get("description"), f"({', '.join(limits)})"])
        )
    if out.get("type") == "object":
        if out.get("additionalProperties", False) is not False:
            raise ValueError("strict tools do not support free-form objects")
        out["additionalProperties"] = False
        # note: a skipped optional field looks like its default, so make the model say it
        out["required"] = list(out.get("properties", {}))
    return out


def strict_schema(model: type[BaseModel]) -> JsonSchema:
    return _rewrite(model.model_json_schema())


SUBMIT_TOOL: Final[ToolParam] = {
    "name": "submit_triage_result",
    "description": "Submit the final triage recommendation for the exception event.",
    "input_schema": strict_schema(TriageResult),
    "strict": True,
}
