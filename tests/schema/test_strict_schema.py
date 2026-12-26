"""The strict tool rules from the API docs, read 2026-12-26, checked without the API."""

from collections.abc import Iterator
from typing import Any

import pytest
from pydantic import BaseModel, Field
from shipdesk_core.schemas import Contract, TriageResult
from shipdesk_core.strict import SUBMIT_TOOL, strict_schema

REJECTED = {
    "oneOf",
    "not",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "maxItems",
    "uniqueItems",
    "patternProperties",
    "prefixItems",
}
UNSUPPORTED_IN_PATTERN = ("(?=", "(?!", "(?<", "\\b", "\\1")


def nodes(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for key in ("properties", "$defs"):
        for child in node.get(key, {}).values():
            yield from nodes(child)
    if "items" in node:
        yield from nodes(node["items"])
    for key in ("anyOf", "allOf"):
        for child in node.get(key, []):
            yield from nodes(child)


def is_recursive(schema: dict[str, Any]) -> bool:
    defs = schema.get("$defs", {})

    def visit(name: str, path: tuple[str, ...]) -> bool:
        if name in path:
            return True
        refs = [n["$ref"].rsplit("/", 1)[-1] for n in nodes(defs[name]) if "$ref" in n]
        return any(visit(ref, (*path, name)) for ref in refs)

    return any(visit(name, ()) for name in defs)


def problems(schema: dict[str, Any]) -> list[str]:
    found = ["recursive"] if is_recursive(schema) else []
    for node in nodes(schema):
        found += sorted(REJECTED & node.keys())
        if node.get("minItems", 0) > 1:
            found.append("minItems")
        if not node.get("$ref", "#/$defs/").startswith("#/$defs/"):
            found.append("external $ref")
        if "anyOf" in node and node.keys() & {"type", "properties"}:
            found.append("anyOf beside type")
        if any(part in node.get("pattern", "") for part in UNSUPPORTED_IN_PATTERN):
            found.append("pattern")
        if any(isinstance(value, dict | list) for value in node.get("enum", [])):
            found.append("enum")
        if node.get("type") == "object":
            if node.get("additionalProperties") is not False:
                found.append("additionalProperties")
            if set(node.get("required", [])) != set(node.get("properties", {})):
                found.append("optional property")
    return found


def test_the_checker_finds_what_pydantic_writes_by_default() -> None:
    assert set(problems(TriageResult.model_json_schema())) == {
        "minimum",
        "maximum",
        "optional property",
    }


def test_the_triage_schema_follows_the_strict_rules() -> None:
    assert problems(strict_schema(TriageResult)) == []


def test_the_submit_tool_is_strict_and_uses_that_schema() -> None:
    assert SUBMIT_TOOL["strict"] is True
    assert SUBMIT_TOOL["input_schema"] == strict_schema(TriageResult)


def test_the_id_format_and_the_limits_survive() -> None:
    schema = strict_schema(TriageResult)
    assert schema["$defs"]["ShipmentId"]["pattern"] == "^SH-[0-9]{4}$"
    assert schema["properties"].keys() == TriageResult.model_fields.keys()
    assert "minimum: 0.0" in schema["properties"]["confidence"]["description"]
    assert schema["properties"]["reasoning"]["maxLength"] == 1200
    assert schema["properties"]["evidence"]["minItems"] == 1


def test_nested_models_are_rewritten_too() -> None:
    class Leg(BaseModel):
        hours: int = Field(gt=0, description="Hours in transit.")
        port: str | None = None

    class Route(Contract):
        legs: list[Leg] = Field(min_length=2)

    schema = strict_schema(Route)
    assert problems(schema) == []
    assert schema["$defs"]["Leg"]["additionalProperties"] is False
    assert schema["$defs"]["Leg"]["properties"]["hours"]["description"] == (
        "Hours in transit. (exclusiveMinimum: 0)"
    )


def test_a_field_may_share_its_name_with_a_keyword() -> None:
    class Odd(Contract):
        default: int = 1
        minimum: int = 2

    assert strict_schema(Odd)["required"] == ["default", "minimum"]


def test_what_cannot_be_rewritten_fails_early() -> None:
    class Free(Contract):
        extra: dict[str, int]

    class Pair(Contract):
        range: tuple[int, int]

    for model in (Free, Pair):
        with pytest.raises(ValueError, match="strict tools do not support"):
            strict_schema(model)
