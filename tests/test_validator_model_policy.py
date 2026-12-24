import copy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts.validate_artifacts import validate_models, validate_opencodex_package

ROOT = Path(__file__).parents[1]
VALIDATOR = ROOT / "scripts" / "validate_artifacts.py"
CLAUDE_PROVIDER = "claude-subscription-directsdk-experimental"
PROVIDER_SET = "{claude-subscription-directsdk-experimental, cursor, opencode-go, opencodex}"


def load_models() -> dict:
    return yaml.safe_load((ROOT / "config" / "models.yml").read_text(encoding="utf-8"))


def load_profile_ids() -> set[str]:
    profiles = yaml.safe_load((ROOT / "config" / "profiles.yml").read_text(encoding="utf-8"))
    return set(profiles["profiles"])



def test_confidential_cursor_alias_requires_explicit_certification(tmp_path: Path) -> None:
    """Break caught: a direct Cursor alias gains confidential access without certification."""
    clone = tmp_path / "design"
    shutil.copytree(ROOT, clone)
    models_path = clone / "config" / "models.yml"
    models = yaml.safe_load(models_path.read_text(encoding="utf-8"))
    models["model_aliases"]["cursor-model-composer-2-5@1"].pop("certification_scope")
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
    assert "certification" in result.stdout.lower()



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


def test_profile_defaults_reject_extra_model_provider(tmp_path: Path) -> None:
    """Break caught: allowed_model_providers gains an unregistered provider."""
    clone = tmp_path / "design"
    shutil.copytree(ROOT, clone)
    profiles_path = clone / "config" / "profiles.yml"
    profiles = yaml.safe_load(profiles_path.read_text(encoding="utf-8"))
    profiles["profile_defaults"]["allowed_model_providers"] = [
        "opencodex",
        "cursor",
        CLAUDE_PROVIDER,
        "opencode-go",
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
    assert f"must equal exactly {PROVIDER_SET}" in result.stdout


def test_profile_override_rejects_extra_model_provider(tmp_path: Path) -> None:
    """Break caught: a single profile overrides allowed providers with an unregistered entry."""
    clone = tmp_path / "design"
    shutil.copytree(ROOT, clone)
    profiles_path = clone / "config" / "profiles.yml"
    profiles = yaml.safe_load(profiles_path.read_text(encoding="utf-8"))
    profiles["profiles"]["general"]["allowed_model_providers"] = [
        "opencodex",
        "cursor",
        CLAUDE_PROVIDER,
        "opencode-go",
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
    assert f"must equal exactly {PROVIDER_SET}" in result.stdout


def test_models_registry_rejects_extra_provider(tmp_path: Path) -> None:
    """Break caught: models.yml providers gains an unregistered provider entry."""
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
    assert f"must define exactly {PROVIDER_SET}" in result.stdout


def test_models_schema_rejects_extra_provider_id() -> None:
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

    validator.validate(["cursor", "opencodex", CLAUDE_PROVIDER, "opencode-go"])
    validator.validate([CLAUDE_PROVIDER, "opencodex", "cursor", "opencode-go"])

    for candidate in (
        ["cursor", "opencodex", CLAUDE_PROVIDER, "opencode-go", "anthropic"],
        ["cursor", "opencodex", CLAUDE_PROVIDER],
        ["cursor", "opencodex"],
        ["cursor"],
        ["openai-api", "cursor"],
    ):
        assert list(validator.iter_errors(candidate))


@pytest.mark.parametrize(
    ("field", "invalid"),
    [("auth_type", "api_key"), ("base_url", ""), ("api_key_env", "ANTHROPIC_API_KEY")],
)
def test_claude_subscription_provider_rejects_invalid_transport(field: str, invalid: str) -> None:
    models = load_models()
    models["providers"][CLAUDE_PROVIDER][field] = invalid
    errors: list[str] = []
    validate_models(models, load_profile_ids(), errors)
    assert any(f"providers.{CLAUDE_PROVIDER}.{field}" in error for error in errors)



@pytest.mark.parametrize(
    ("field", "invalid"),
    [("base_url", ""), ("api_key_env", "OPENCODE_API_KEY"), ("api_mode", "codex_responses")],
)
def test_opencode_go_provider_rejects_invalid_transport(field: str, invalid: str) -> None:
    models = load_models()
    models["providers"]["opencode-go"][field] = invalid
    errors: list[str] = []
    validate_models(models, load_profile_ids(), errors)
    assert any(f"providers.opencode-go.{field}" in error for error in errors)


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


def test_profile_model_defaults_are_inherited_without_profile_override() -> None:
    """Break caught: every profile is forced to carry a duplicate model policy."""
    models = load_models()
    profile_ids = load_profile_ids()
    models["profile_model_overrides"] = {}

    errors: list[str] = []
    validate_models(models, profile_ids, errors)

    assert not errors


def test_profile_model_override_deep_merges_defaults() -> None:
    """Break caught: a partial override discards inherited selectable aliases."""
    models = load_models()
    profile_ids = load_profile_ids()
    models["profile_model_overrides"]["discussion"] = {
        "default_alias": "opencodex-reasoning@1"
    }

    errors: list[str] = []
    validate_models(models, profile_ids, errors)

    assert not errors


def test_profile_model_defaults_are_required() -> None:
    """Break caught: legacy profile_model_policies replaces required inheritance defaults."""
    models = load_models()
    profile_ids = load_profile_ids()
    legacy_policy = copy.deepcopy(models["profile_model_defaults"])
    models.pop("profile_model_defaults")
    models.pop("profile_model_overrides")
    models["profile_model_policies"] = {
        profile_id: copy.deepcopy(legacy_policy) for profile_id in profile_ids
    }

    errors: list[str] = []
    validate_models(models, profile_ids, errors)

    assert any("profile_model_defaults" in error for error in errors), errors
    assert any("profile_model_policies" in error and "obsolete" in error for error in errors), errors


def test_effective_default_alias_must_be_selectable_and_resolvable() -> None:
    """Break caught: an inherited default alias is not a selectable registry alias."""
    models = load_models()
    profile_ids = load_profile_ids()
    models["profile_model_defaults"]["default_alias"] = "missing@1"
    models["profile_model_defaults"]["selectable_aliases"].append("missing@1")

    errors: list[str] = []
    validate_models(models, profile_ids, errors)

    assert any("must resolve to a model alias" in error for error in errors), errors


def test_alias_provider_ids_are_limited_to_registry_providers() -> None:
    """Break caught: an alias points at a provider added outside the registry contract."""
    models = load_models()
    profile_ids = load_profile_ids()
    models["providers"]["anthropic"] = {"enabled": True}
    models["model_aliases"]["opencodex-default@1"]["provider_id"] = "anthropic"

    errors: list[str] = []
    validate_models(models, profile_ids, errors)

    assert any(
        "model_aliases.opencodex-default@1: references unknown provider" in error
        for error in errors
    ), errors


def test_effective_default_provider_must_be_enabled() -> None:
    """Break caught: an inherited default points at a disabled provider."""
    models = load_models()
    profile_ids = load_profile_ids()
    models["providers"]["opencodex"]["enabled"] = False

    errors: list[str] = []
    validate_models(models, profile_ids, errors)

    assert any("provider is disabled" in error for error in errors), errors


def test_opencodex_plugin_files_are_required(tmp_path: Path) -> None:
    """Break caught: the registry points at a plugin package that is not installed."""
    errors: list[str] = []
    validate_opencodex_package(tmp_path, errors)

    assert any("opencodex/provider-plugin/opencodex/plugin.yaml" in error for error in errors)
    assert any("opencodex/provider-plugin/opencodex/__init__.py" in error for error in errors)