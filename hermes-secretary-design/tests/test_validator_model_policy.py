import copy
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

from scripts.validate_artifacts import validate_models, validate_opencodex_package

ROOT = Path(__file__).parents[1]
VALIDATOR = ROOT / "scripts" / "validate_artifacts.py"


def load_models() -> dict:
    return yaml.safe_load((ROOT / "config" / "models.yml").read_text(encoding="utf-8"))


def load_profile_ids() -> set[str]:
    profiles = yaml.safe_load((ROOT / "config" / "profiles.yml").read_text(encoding="utf-8"))
    return set(profiles["profiles"])



def test_cursor_direct_provider_must_keep_hermes_tool_loop(tmp_path: Path) -> None:
    """Break caught: the provider stops delegating tool execution to Hermes."""
    clone = tmp_path / "design"
    shutil.copytree(ROOT, clone)
    models_path = clone / "config" / "models.yml"
    models = yaml.safe_load(models_path.read_text(encoding="utf-8"))
    models["providers"]["cursor"]["native_tools_via"] = "cursor"
    models_path.write_text(
        yaml.safe_dump(models, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(clone)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "hermes_openai_tool_loop" in result.stdout


def test_profile_defaults_reject_third_model_provider(tmp_path: Path) -> None:
    """Break caught: allowed_model_providers gains a third provider beyond cursor/opencodex."""
    clone = tmp_path / "design"
    shutil.copytree(ROOT, clone)
    profiles_path = clone / "config" / "profiles.yml"
    profiles = yaml.safe_load(profiles_path.read_text(encoding="utf-8"))
    profiles["profile_defaults"]["allowed_model_providers"] = [
        "opencodex",
        "cursor",
        "anthropic",
    ]
    profiles_path.write_text(
        yaml.safe_dump(profiles, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(clone)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "allowed_model_providers" in result.stdout
    assert "must equal exactly {cursor, opencodex}" in result.stdout


def test_profile_override_rejects_third_model_provider(tmp_path: Path) -> None:
    """Break caught: a single profile overrides allowed providers with a third entry."""
    clone = tmp_path / "design"
    shutil.copytree(ROOT, clone)
    profiles_path = clone / "config" / "profiles.yml"
    profiles = yaml.safe_load(profiles_path.read_text(encoding="utf-8"))
    profiles["profiles"]["general"]["allowed_model_providers"] = [
        "opencodex",
        "cursor",
        "openai-api",
    ]
    profiles_path.write_text(
        yaml.safe_dump(profiles, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(clone)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "profiles.general.allowed_model_providers" in result.stdout
    assert "must equal exactly {cursor, opencodex}" in result.stdout


def test_models_registry_rejects_third_provider(tmp_path: Path) -> None:
    """Break caught: models.yml providers gains a third provider entry."""
    clone = tmp_path / "design"
    shutil.copytree(ROOT, clone)
    models_path = clone / "config" / "models.yml"
    models = yaml.safe_load(models_path.read_text(encoding="utf-8"))
    models["providers"]["anthropic"] = {"type": "hermes_builtin", "enabled": True}
    models_path.write_text(
        yaml.safe_dump(models, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(clone)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "config/models.yml.providers" in result.stdout
    assert "must define exactly {cursor, opencodex}" in result.stdout


def test_models_schema_rejects_third_provider_id() -> None:
    """Break caught: models.schema.json still permits arbitrary provider property names."""
    import json

    from jsonschema import Draft202012Validator

    schema = json.loads((ROOT / "schemas" / "models.schema.json").read_text(encoding="utf-8"))
    models = yaml.safe_load((ROOT / "config" / "models.yml").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(models)

    models["providers"]["anthropic"] = {"type": "hermes_builtin", "enabled": True}
    errors = sorted(Draft202012Validator(schema).iter_errors(models), key=lambda e: e.path)
    assert errors
    assert any("anthropic" in e.message for e in errors)


def test_profiles_schema_allowed_providers_exact_set() -> None:
    """Break caught: profiles.schema.json still allows arbitrary provider ids or extras."""
    import json

    from jsonschema import Draft202012Validator

    schema = json.loads((ROOT / "schemas" / "profiles.schema.json").read_text(encoding="utf-8"))
    allowed_schema = schema["$defs"]["allowedModelProvidersExact"]
    validator = Draft202012Validator(allowed_schema)

    validator.validate(["cursor", "opencodex"])
    validator.validate(["opencodex", "cursor"])

    for candidate in (
        ["cursor", "opencodex", "anthropic"],
        ["cursor"],
        ["openai-api", "cursor"],
    ):
        assert list(validator.iter_errors(candidate))



def test_opencodex_provider_contract_fields_are_enforced() -> None:
    """Break caught: an OpenCodex registry field drifts from the loopback contract."""
    models = load_models()
    profile_ids = load_profile_ids()
    invalid_values = {
        "type": "hermes_builtin",
        "plugin_name": "openai",
        "enabled": False,
        "base_url": "http://127.0.0.1:10101/v1",
        "api_mode": "chat_completions",
        "health_url": "http://127.0.0.1:10101/healthz",
        "api_key_env": "OPENAI_API_KEY",
    }

    for field, invalid_value in invalid_values.items():
        candidate = copy.deepcopy(models)
        candidate["providers"]["opencodex"][field] = invalid_value
        errors: list[str] = []
        validate_models(candidate, profile_ids, errors)
        assert any(
            f"config/models.yml.providers.opencodex.{field}" in error for error in errors
        ), errors


def _model_errors(models: dict) -> list[str]:
    errors: list[str] = []
    validate_models(models, load_profile_ids(), errors)
    return errors


def test_checked_in_profile_models_are_valid() -> None:
    assert _model_errors(load_models()) == []


def test_profile_models_defaults_are_required() -> None:
    models = load_models()
    models["profile_models"].pop("defaults")

    assert any("profile_models.defaults" in error for error in _model_errors(models))


def test_unlisted_profiles_need_no_entry() -> None:
    models = load_models()
    models["profile_models"] = {"defaults": models["profile_models"]["defaults"]}

    assert _model_errors(models) == []


def test_profile_models_rejects_unknown_profile_ids() -> None:
    models = load_models()
    models["profile_models"]["no_such_profile"] = {"provider": "opencodex", "model": "x"}

    assert any(
        "profile_models.no_such_profile" in error and "unknown profile" in error
        for error in _model_errors(models)
    )


def test_profile_model_entry_needs_a_registered_provider() -> None:
    models = load_models()
    models["profile_models"]["bot_admin"] = {"provider": "openrouter", "model": "x"}

    assert any(
        "profile_models.bot_admin.provider" in error for error in _model_errors(models)
    )


def test_profile_model_entry_needs_a_model() -> None:
    models = load_models()
    models["profile_models"]["bot_admin"] = {"provider": "opencodex", "model": ""}

    assert any("profile_models.bot_admin.model" in error for error in _model_errors(models))


def test_profile_model_entry_rejects_a_disabled_provider() -> None:
    models = load_models()
    models["providers"]["cursor"]["enabled"] = False
    models["profile_models"]["bot_admin"] = {"provider": "cursor", "model": "x"}

    assert any("provider is disabled" in error for error in _model_errors(models))


def test_moa_entry_needs_reference_models_and_an_aggregator() -> None:
    models = load_models()
    models["profile_models"]["discussion_moa"] = {"moa": {"reference_models": []}}

    errors = _model_errors(models)

    assert any("profile_models.discussion_moa.moa.reference_models" in e for e in errors), errors
    assert any("profile_models.discussion_moa.moa.aggregator" in e for e in errors), errors


def test_moa_slots_need_registered_providers() -> None:
    models = load_models()
    models["profile_models"]["discussion_moa"]["moa"]["reference_models"][0]["provider"] = "openrouter"

    assert any(
        "profile_models.discussion_moa.moa.reference_models[0].provider" in error
        for error in _model_errors(models)
    )


def test_alias_era_model_keys_are_obsolete() -> None:
    models = load_models()
    models["model_aliases"] = {}
    models["profile_model_defaults"] = {}
    models["profile_model_overrides"] = {}
    models["moa_policies"] = {}

    errors = _model_errors(models)

    for key in ("model_aliases", "profile_model_defaults", "profile_model_overrides", "moa_policies"):
        assert any(key in error and "obsolete" in error for error in errors), (key, errors)


def test_service_models_are_set_directly() -> None:
    models = load_models()
    models["service_models"]["persona"] = {"provider": "openrouter", "model": "x"}

    assert any(
        "service_models.persona.provider" in error for error in _model_errors(models)
    )


def test_opencodex_plugin_files_are_required(tmp_path: Path) -> None:
    """Break caught: the registry points at a plugin package that is not installed."""
    errors: list[str] = []
    validate_opencodex_package(tmp_path, errors)

    assert any("opencodex/provider-plugin/opencodex/plugin.yaml" in error for error in errors)
    assert any("opencodex/provider-plugin/opencodex/__init__.py" in error for error in errors)