from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]


def _chat_operation() -> dict:
    spec = yaml.safe_load(
        (ROOT / "api" / "cursor-adapter.openapi.yaml").read_text(encoding="utf-8")
    )
    return spec["paths"]["/chat/completions"]["post"]


def test_request_model_is_the_authoritative_certified_alias() -> None:
    """Break caught: raw upstream model IDs bypass policy alias certification."""
    spec = yaml.safe_load(
        (ROOT / "api" / "cursor-adapter.openapi.yaml").read_text(encoding="utf-8")
    )
    model_schema = spec["components"]["schemas"]["ChatCompletionRequest"]["properties"][
        "model"
    ]

    assert model_schema["pattern"] == r"^(?:[a-z][a-z0-9-]*@[1-9][0-9]*|cursor-model-[0-9a-f]{2,1024}@1)$"
    assert "authoritative" in model_schema["description"].lower()


def test_dynamic_policy_headers_are_optional_defense_in_depth() -> None:
    """Break caught: the contract requires headers the pinned plugin may not emit."""
    parameters = {item["name"]: item for item in _chat_operation()["parameters"]}

    assert parameters["X-Hermes-Model-Alias"]["required"] is False
    assert parameters["X-Hermes-Data-Classification"]["required"] is False
    description = parameters["X-Hermes-Data-Classification"]["description"].lower()
    assert "confidential" in description
    assert "public" in description
    assert "cursor-auto@1" in parameters["X-Hermes-Data-Classification"]["description"]


def test_provider_plugin_uses_certified_alias_ids() -> None:
    """Break caught: provider discovery falls back to an uncertified raw model ID."""
    plugin = (
        ROOT / "cursor" / "provider-plugin" / "cursor" / "__init__.py"
    ).read_text(encoding="utf-8")

    assert 'fallback_models=("cursor-auto@1", "cursor-confidential@1")' in plugin
    assert 'default_aux_model="cursor-auto@1"' in plugin


def test_no_cursor_alias_allows_restricted_data() -> None:
    """Break caught: a Cursor alias accidentally permits RESTRICTED material."""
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
