import pytest
from pydantic import JsonValue
from shipdesk_core.fixtures import load_shipments
from shipdesk_core.redaction import REDACTED, redact


@pytest.mark.parametrize(
    "secret",
    [
        "CUST-10001",
        "jane.doe+x@mail.example.com",
        "+49 (0)30 1234-5678",
        "+923001234567",
        "(555) 123-4567",
        "555-123-4567",
        "0300-1234567",
        "0300 123 4567",
        "03001234567",
        "5551234567",
        "1-800-555-1234",
    ],
)
def test_personal_data_is_scrubbed(secret: str) -> None:
    assert redact(f"call {secret} now") == f"call {REDACTED} now"


@pytest.mark.parametrize(
    "text",
    [
        "SH-0001",
        "EV-0001",
        "2026-02-17T01:30:00Z",
        "2026-02-17T01:30:00+00:00",
        "16.5 C",
        "1767225600",
        "0.5551234567",
        "tracking 123456789012",
        "JD014600006281230704",
        "0f8fad5b-0300-1234-4567-70867728950e",
    ],
)
def test_operational_data_survives(text: str) -> None:
    assert redact(text) == text


def test_nested_values_and_input_untouched() -> None:
    original: dict[str, JsonValue] = {
        "a": [{"customer_ref": "Jane", "n": 1}],
        "note": "x@y.example",
    }
    assert redact(original) == {"a": [{"customer_ref": REDACTED, "n": 1}], "note": REDACTED}
    assert original["a"] == [{"customer_ref": "Jane", "n": 1}]


def test_tuples_and_keys_are_scrubbed() -> None:
    assert redact({"x@y.example": ("x@y.example", 1)}) == {REDACTED: [REDACTED, 1]}


def test_no_fixture_customer_ref_gets_through() -> None:
    for shipment in load_shipments().values():
        assert shipment.customer_ref not in str(redact(shipment.model_dump(mode="json")))
        assert shipment.customer_ref not in str(redact(shipment.model_dump_json()))
