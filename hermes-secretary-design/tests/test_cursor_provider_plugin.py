"""Behavioral contract tests for the Hermes Cursor model-provider plugin."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
PLUGIN_DIR = ROOT / "cursor" / "provider-plugin" / "cursor"
PLUGIN_INIT = PLUGIN_DIR / "__init__.py"
PLUGIN_MANIFEST = PLUGIN_DIR / "plugin.yaml"
PLUGIN_README = PLUGIN_DIR / "README.md"

CERTIFIED_POLICY_ALIASES = ("cursor-auto@1", "cursor-confidential@1")
RAW_CURSOR_MODEL_IDS = ("cursor-auto", "cursor-confidential")


def _load_plugin_module(monkeypatch):
    """Import the plugin against a minimal Hermes provider registry stub."""
    registry = {}
    aliases = {}

    providers = types.ModuleType("providers")
    providers_base = types.ModuleType("providers.base")

    class FakeProviderProfile:
        def __init__(self, **fields):
            self.__dict__.update(fields)

    def register_provider(profile):
        registry[profile.name] = profile
        for alias in profile.aliases:
            aliases[alias] = profile.name

    def get_provider_profile(name):
        return registry.get(aliases.get(name, name))

    providers.register_provider = register_provider
    providers.get_provider_profile = get_provider_profile
    providers.list_providers = lambda: list(registry.values())
    providers_base.ProviderProfile = FakeProviderProfile
    monkeypatch.setitem(sys.modules, "providers", providers)
    monkeypatch.setitem(sys.modules, "providers.base", providers_base)

    module_name = "_hermes_secretary_cursor_provider_plugin_test"
    spec = importlib.util.spec_from_file_location(
        module_name,
        PLUGIN_INIT,
        submodule_search_locations=[str(PLUGIN_DIR)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, module_name, module)
    spec.loader.exec_module(module)
    return module, registry


def _cursor_profile(monkeypatch):
    _, registry = _load_plugin_module(monkeypatch)
    profile = registry.get("cursor")
    assert profile is not None, "cursor profile must register at import time"
    return profile, registry


def test_plugin_manifest_matches_hermes_model_provider_contract() -> None:
    """Break caught: Hermes cannot discover the plugin because manifest metadata drifts."""
    manifest = yaml.safe_load(PLUGIN_MANIFEST.read_text(encoding="utf-8"))

    assert manifest["name"] == "cursor"
    assert manifest["kind"] == "model-provider"
    assert manifest["version"] == "1.0.0"
    assert manifest["compatibility"]["hermes_version"] == "0.19.0"
    assert manifest["compatibility"]["hermes_commit"] == (
        "3ef6bbd201263d354fd83ec55b3c306ded2eb72a"
    )


def test_plugin_registers_exactly_one_cursor_profile(monkeypatch) -> None:
    """Break caught: duplicate or missing cursor profile registration."""
    profile, registry = _cursor_profile(monkeypatch)

    assert list(registry) == ["cursor"]
    assert profile.name == "cursor"
    assert profile.aliases == ("cursor-proxy", "cursor-adapter")


def test_profile_uses_adapter_auth_env_and_chat_completions_mode(monkeypatch) -> None:
    """Break caught: the plugin points at the wrong transport or credential surface."""
    profile, _ = _cursor_profile(monkeypatch)

    assert profile.api_mode == "chat_completions"
    assert profile.auth_type == "api_key"
    assert profile.env_vars == (
        "HERMES_CURSOR_ADAPTER_KEY",
        "HERMES_CURSOR_ADAPTER_BASE_URL",
    )
    assert profile.base_url == "http://127.0.0.1:8764/v1"


def test_profile_disables_vision_support(monkeypatch) -> None:
    """Break caught: Cursor vision leaks into Hermes without an explicit unsupported flag."""
    profile, _ = _cursor_profile(monkeypatch)

    assert profile.supports_vision is False


def test_profile_exposes_only_certified_policy_aliases_for_aux_and_catalog(
    monkeypatch,
) -> None:
    """Break caught: raw Cursor IDs or uncertified aliases enter the provider catalog."""
    profile, _ = _cursor_profile(monkeypatch)

    assert profile.fallback_models == CERTIFIED_POLICY_ALIASES
    assert profile.default_aux_model == "cursor-auto@1"

    exposed_models = {profile.default_aux_model, *profile.fallback_models}
    for model_id in exposed_models:
        assert model_id.endswith("@1")
        assert model_id not in RAW_CURSOR_MODEL_IDS


def test_profile_does_not_pin_models_url_separately_from_base_url(monkeypatch) -> None:
    """Break caught: a hard-coded models_url ignores adapter base URL overrides."""
    profile, _ = _cursor_profile(monkeypatch)

    assert "models_url" not in profile.__dict__



def test_plugin_readme_documents_install_path_and_required_env_vars() -> None:
    """Break caught: operators cannot install the plugin or wire adapter credentials."""
    readme = PLUGIN_README.read_text(encoding="utf-8")

    assert "$HERMES_HOME/plugins/model-providers/cursor/" in readme
    assert "HERMES_CURSOR_ADAPTER_KEY" in readme
    assert "HERMES_CURSOR_ADAPTER_BASE_URL" in readme
    assert "cursor-auto@1" in readme
    assert "cursor-confidential@1" in readme
    assert "cursor-auto" not in readme.replace("cursor-auto@1", "")


def test_plugin_import_documents_hermes_providers_stub_in_ci(monkeypatch) -> None:
    """Hermes 0.19 providers module is unavailable in CI; tests use a minimal registry stub."""
    module, registry = _load_plugin_module(monkeypatch)
    assert module is not None
    assert "cursor" in registry
    assert "providers" in sys.modules


def test_profile_default_aux_model_is_certified_policy_alias(monkeypatch) -> None:
    profile, _ = _cursor_profile(monkeypatch)
    assert profile.default_aux_model in CERTIFIED_POLICY_ALIASES


def test_profile_fallback_models_are_certified_policy_aliases(monkeypatch) -> None:
    profile, _ = _cursor_profile(monkeypatch)
    assert profile.fallback_models == CERTIFIED_POLICY_ALIASES


def test_get_provider_profile_resolves_cursor_aliases(monkeypatch) -> None:
    _, registry = _load_plugin_module(monkeypatch)
    from providers import get_provider_profile

    assert get_provider_profile("cursor-proxy").name == "cursor"
    assert get_provider_profile("cursor-adapter").name == "cursor"


def test_cli_autostart_starts_supervisor_before_model_discovery(monkeypatch, tmp_path) -> None:
    module, _ = _load_plugin_module(monkeypatch)
    script = tmp_path / "runtime_supervisor.py"
    script.write_text("# supervisor\n", encoding="utf-8")
    states = iter([False, True])
    calls = []

    monkeypatch.setattr(module, "_adapter_is_healthy", lambda env: next(states))
    monkeypatch.setattr(module.subprocess, "Popen", lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)

    assert module._start_cursor_runtime_for_cli(
        {
            "HERMES_CURSOR_CLI_AUTOSTART": "true",
            "HERMES_CURSOR_RUNTIME_SUPERVISOR_SCRIPT": str(script),
        }
    ) is True
    assert len(calls) == 1
    assert calls[0]["shell"] is False
    assert calls[0]["args"][1] == str(script)
    assert calls[0]["env"]["HERMES_CURSOR_RUNTIME_SUPERVISOR_STARTED"] == "1"
