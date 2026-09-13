import json
from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_runtime_boundaries_have_dedicated_schemas() -> None:
    """Break caught: runtime components exchange prose-only, divergent payloads."""
    expected = {
        "specialist-message.schema.json",
        "runtime-event.schema.json",
        "aggregated-discussion.schema.json",
    }
    actual = {path.name for path in (ROOT / "schemas").glob("*.json")}
    assert expected <= actual


def test_specialist_message_does_not_accept_trusted_transport_fields() -> None:
    """Break caught: caller identity or endpoint becomes model-controlled input."""
    schema_path = ROOT / "schemas" / "specialist-message.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    request = schema.get("$defs", {}).get("request", schema)
    request_properties = request["properties"]

    assert "caller_profile_id" not in request_properties
    assert "base_url" not in request_properties
    assert "url" not in request_properties
    assert "api_key" not in request_properties
    assert request_properties["target"]["pattern"] == "^[a-z][a-z0-9_]{0,47}$"
    assert request_properties["message"]["minLength"] == 1
    assert request_properties["message"]["maxLength"] == 32768
    assert "PUBLIC" in request_properties["classification"]["enum"]
    assert "caller" not in request_properties
