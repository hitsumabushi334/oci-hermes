from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
OPENAPI = ROOT / "api" / "cursor-direct-provider.openapi.yaml"


def _spec() -> dict:
    return yaml.safe_load(OPENAPI.read_text(encoding="utf-8"))


def test_request_model_is_a_readable_versioned_alias() -> None:
    model_schema = _spec()["components"]["schemas"]["ChatCompletionRequest"][
        "properties"
    ]["model"]

    assert model_schema["pattern"] == (
        r"^cursor-model-[a-z0-9][a-z0-9-]{0,127}@[1-9][0-9]*$"
    )
    assert "wire" in model_schema["description"].lower()


def test_streaming_and_session_correlation_are_explicit() -> None:
    properties = _spec()["components"]["schemas"]["ChatCompletionRequest"][
        "properties"
    ]

    assert properties["stream"] == {"type": "boolean", "const": True}
    assert properties["hermes_session_id"]["type"] == "string"
    operation = _spec()["paths"]["/v1/chat/completions"]["post"]
    parameter_names = {item["name"] for item in operation.get("parameters", [])}
    assert not {
        "X-Hermes-Model-Alias",
        "X-Hermes-Data-Classification",
        "X-Hermes-Turn-Nonce",
    } & parameter_names


def test_no_cursor_alias_allows_restricted_data() -> None:
    models = yaml.safe_load(
        (ROOT / "config" / "models.yml").read_text(encoding="utf-8")
    )
    cursor_aliases = {
        alias: config
        for alias, config in models["model_aliases"].items()
        if config["provider_id"] == "cursor"
    }
    assert cursor_aliases
    assert all(
        "RESTRICTED" not in config["allowed_classifications"]
        for config in cursor_aliases.values()
    )
