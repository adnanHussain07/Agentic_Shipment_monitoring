from typing import Any

import pytest
from pydantic import ValidationError
from shipdesk_core.schemas import (
    CheckCustomsCalendarInput,
    ExceptionEvent,
    GetShipmentHistoryInput,
    RawPayload,
    Shipment,
    TriageResult,
    json_schema_2020_12,
)

VALID: dict[str, Any] = {
    "shipment_id": "SH-0001",
    "exception_type": "customs_hold",
    "is_false_positive": True,
    "confidence": 0.9,
    "recommended_action": "no_action",
    "reasoning": "Public holiday.",
    "evidence": ["1 January is a holiday in DE"],
}


def test_valid_result_gets_safe_defaults() -> None:
    result = TriageResult.model_validate(VALID)
    assert result.is_downstream_effect is False
    assert result.injection_suspected is False


@pytest.mark.parametrize("confidence", [0.0, 1.0])
def test_confidence_bounds_are_inclusive(confidence: float) -> None:
    assert TriageResult.model_validate(VALID | {"confidence": confidence}).confidence == confidence


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("confidence", -0.01),
        ("confidence", 1.01),
        ("exception_type", "alien_abduction"),
        ("recommended_action", "reroute_now"),
        ("shipment_id", "0001"),
        ("reasoning", "x" * 1201),
        ("evidence", []),
        ("made_up_field", 1),
    ],
)
def test_invalid_result_is_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError) as exc:
        TriageResult.model_validate(VALID | {field: value})
    assert exc.value.errors()[0]["loc"] == (field,)


@pytest.mark.parametrize("field", list(VALID))
def test_required_fields(field: str) -> None:
    with pytest.raises(ValidationError):
        TriageResult.model_validate({k: v for k, v in VALID.items() if k != field})


def test_raw_payload_rejects_undeclared_text() -> None:
    with pytest.raises(ValidationError):
        RawPayload.model_validate({"notes": "ok", "comment": "sneaky text"})


def test_event_time_needs_a_timezone() -> None:
    event = {
        "event_id": "EV-0001",
        "shipment_id": "SH-0001",
        "carrier": "dhl",
        "event_code": "HE",
        "occurred_at": "2026-01-01T07:15:00",
    }
    with pytest.raises(ValidationError):
        ExceptionEvent.model_validate(event)
    event["occurred_at"] += "Z"
    assert ExceptionEvent.model_validate(event).raw_payload.notes is None


@pytest.mark.parametrize(
    ("cold_chain", "temp_range"), [(True, None), (False, (2, 8)), (True, (8, 2))]
)
def test_cold_chain_needs_a_sane_range(cold_chain: bool, temp_range: object) -> None:
    with pytest.raises(ValidationError, match="temp_range_c"):
        Shipment.model_validate(
            {
                "shipment_id": "SH-0001",
                "carrier": "dhl",
                "origin_country": "US",
                "destination_country": "DE",
                "mode": "air",
                "cold_chain": cold_chain,
                "temp_range_c": temp_range,
                "sla_hours": 24,
                "customer_ref": "CUST-1",
                "scans": [],
            }
        )


def test_json_schema_shares_defs() -> None:
    schema = json_schema_2020_12(GetShipmentHistoryInput, CheckCustomsCalendarInput, TriageResult)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    defs = schema["$defs"]
    assert {"ShipmentId", "CountryCode", "IsoDate"} <= defs.keys()
    ref = {"$ref": "#/$defs/ShipmentId"}
    for model in ("GetShipmentHistoryInput", "TriageResult"):
        assert defs[model]["properties"]["shipment_id"] == ref
