import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]
VALIDATOR = ROOT / "scripts" / "validate_artifacts.py"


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
