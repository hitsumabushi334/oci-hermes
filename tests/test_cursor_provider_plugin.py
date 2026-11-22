"""Behavioral contract tests for the Hermes Cursor direct provider plugin."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]
PLUGIN_DIR = ROOT / "cursor" / "provider-plugin" / "cursor"
PLUGIN_INIT = PLUGIN_DIR / "__init__.py"
PLUGIN_MANIFEST = PLUGIN_DIR / "plugin.yaml"
PLUGIN_README = PLUGIN_DIR / "README.md"


def _load_plugin_module(monkeypatch):
    """Import the plugin against a minimal Hermes provider registry stub."""
    monkeypatch.setenv("HERMES_CURSOR_DIRECT_AUTOSTART", "false")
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
    # Isolate from a locally installed Hermes whose ~/.hermes/.env may enable
    # the direct runtime; the dotenv contract is covered by explicit tests.
    hermes_cli = types.ModuleType("hermes_cli")
    hermes_cli_config = types.ModuleType("hermes_cli.config")
    hermes_cli_config.get_env_value_prefer_dotenv = lambda name: ""
    hermes_cli.config = hermes_cli_config
    monkeypatch.setitem(sys.modules, "hermes_cli", hermes_cli)
    monkeypatch.setitem(sys.modules, "hermes_cli.config", hermes_cli_config)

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
    module, registry = _load_plugin_module(monkeypatch)
    profile = registry.get("cursor")
    assert profile is not None, "cursor profile must register at import time"
    return module, profile, registry


def _direct_env(tmp_path: Path) -> dict[str, str]:
    key_file = tmp_path / "cursor-direct.key"
    access_file = tmp_path / "cursor-access.token"
    refresh_file = tmp_path / "cursor-refresh.token"
    key_file.write_text("local-secret\n", encoding="utf-8")
    access_file.write_text("cursor-secret\n", encoding="utf-8")
    refresh_file.write_text("cursor-refresh-secret\n", encoding="utf-8")
    return {
        "HERMES_CURSOR_DIRECT_AUTOSTART": "true",
        "HERMES_CURSOR_DIRECT_NODE": "node.exe" if sys.platform == "win32" else "node",
        "HERMES_CURSOR_DIRECT_HOST": "127.0.0.1",
        "HERMES_CURSOR_DIRECT_PORT": "8764",
        "HERMES_CURSOR_DIRECT_KEY_FILE": str(key_file),
        "CURSOR_ACCESS_TOKEN_FILE": str(access_file),
        "CURSOR_REFRESH_TOKEN_FILE": str(refresh_file),
        "HERMES_CURSOR_DIRECT_DIAGNOSTICS_FILE": str(tmp_path / "diagnostics.jsonl"),
        "HERMES_CURSOR_DIRECT_KEY": "must-not-reach-child",
        "CURSOR_ACCESS_TOKEN": "must-not-reach-child",
    }


class FakeProcess:
    pid = 1234


def test_plugin_manifest_matches_hermes_model_provider_contract() -> None:
    manifest = yaml.safe_load(PLUGIN_MANIFEST.read_text(encoding="utf-8"))

    assert manifest["name"] == "cursor"
    assert manifest["kind"] == "model-provider"
    assert manifest["version"] == "2.0.0"
    assert manifest["compatibility"]["hermes_version"] == "0.22.4"
    assert manifest["compatibility"]["hermes_release"] == "2026.9.24"
    assert manifest["compatibility"]["hermes_commit"] == (
        "4d04303818b61bf3aa09278af48356315515965b"
    )


def test_plugin_registers_exactly_one_direct_profile(monkeypatch) -> None:
    _, profile, registry = _cursor_profile(monkeypatch)

    assert list(registry) == ["cursor"]
    assert profile.aliases == (
        "cursor-direct",
        "cursor-proxy",
        "cursor-adapter",
    )


def test_profile_uses_direct_loopback_and_dynamic_catalog(monkeypatch) -> None:
    _, profile, _ = _cursor_profile(monkeypatch)

    assert profile.api_mode == "chat_completions"
    assert profile.auth_type == "api_key"
    assert profile.env_vars == ("HERMES_CURSOR_DIRECT_KEY",)
    assert profile.base_url == "http://127.0.0.1:8764/v1"
    assert profile.fallback_models == ()
    assert profile.default_aux_model == ""
    assert profile.supports_vision is False
    assert "models_url" not in profile.__dict__


def test_profile_injects_session_id_without_prompt_content(monkeypatch) -> None:
    _, profile, _ = _cursor_profile(monkeypatch)

    assert profile.build_extra_body(session_id="session-123") == {
        "hermes_session_id": "session-123"
    }
    assert profile.build_extra_body(session_id=None, prompt="secret") == {}


def test_get_provider_profile_resolves_legacy_aliases(monkeypatch) -> None:
    _load_plugin_module(monkeypatch)
    from providers import get_provider_profile

    assert get_provider_profile("cursor-direct").name == "cursor"
    assert get_provider_profile("cursor-proxy").name == "cursor"
    assert get_provider_profile("cursor-adapter").name == "cursor"


def test_readme_documents_direct_runtime_without_cursor_cli_or_acp() -> None:
    readme = PLUGIN_README.read_text(encoding="utf-8")

    assert "$HERMES_HOME/plugins/model-providers/cursor/" in readme
    assert "HERMES_CURSOR_DIRECT_KEY_FILE" in readme
    assert "CURSOR_API_KEY_FILE" in readme
    assert "CURSOR_ACCESS_TOKEN_FILE" in readme
    assert "CURSOR_REFRESH_TOKEN_FILE" in readme
    assert "Node.js 20.11" in readme
    assert "Composer 2.5" in readme
    assert "does not use the Cursor CLI or ACP" in readme


def test_cli_autostart_launches_checked_in_node_bundle(monkeypatch, tmp_path) -> None:
    module, _, _ = _cursor_profile(monkeypatch)
    env = _direct_env(tmp_path)
    states = iter(["down", "healthy"])
    launched = {}

    monkeypatch.setattr(
        module,
        "_direct_runtime_health_status",
        lambda _env: next(states),
    )
    monkeypatch.setattr(
        module.subprocess,
        "Popen",
        lambda **kwargs: launched.update(kwargs) or FakeProcess(),
    )
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)

    assert module._start_cursor_direct_runtime(env) is True
    assert launched["args"][0].endswith(("node", "node.exe"))
    assert launched["args"][1].endswith("cursor-direct-bridge.mjs")
    assert launched["shell"] is False
    assert launched["stdin"] is subprocess.DEVNULL
    assert launched["stdout"] not in (subprocess.PIPE, subprocess.DEVNULL)
    assert launched["stderr"] not in (subprocess.PIPE, subprocess.DEVNULL)
    assert launched["stdout"].encoding.lower().replace("-", "") == "utf8"
    assert "CURSOR_ACCESS_TOKEN" not in launched["env"]
    assert "HERMES_CURSOR_DIRECT_KEY" not in launched["env"]
    command = " ".join(launched["args"])
    assert "local-secret" not in command
    assert "cursor-secret" not in command
    assert "--local-key-file" in launched["args"]
    assert "--cursor-access-token-file" in launched["args"]
    assert "--cursor-refresh-token-file" in launched["args"]


def test_cli_autostart_accepts_cursor_api_key_file(monkeypatch, tmp_path) -> None:
    module, _, _ = _cursor_profile(monkeypatch)
    env = _direct_env(tmp_path)
    api_key_file = tmp_path / "cursor-api.key"
    api_key_file.write_text("opaque-api-key\n", encoding="utf-8")
    env.pop("CURSOR_ACCESS_TOKEN_FILE")
    env.pop("CURSOR_REFRESH_TOKEN_FILE")
    env["CURSOR_API_KEY_FILE"] = str(api_key_file)
    states = iter(["down", "healthy"])
    launched = {}

    monkeypatch.setattr(
        module,
        "_direct_runtime_health_status",
        lambda _env: next(states),
    )
    monkeypatch.setattr(
        module.subprocess,
        "Popen",
        lambda **kwargs: launched.update(kwargs) or FakeProcess(),
    )
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)

    assert module._start_cursor_direct_runtime(env) is True
    assert "--cursor-api-key-file" in launched["args"]
    assert "--cursor-access-token-file" not in launched["args"]
    assert "opaque-api-key" not in " ".join(launched["args"])


def test_cli_autostart_defaults_to_direct_key_file_from_dotenv(monkeypatch) -> None:
    module, _, _ = _cursor_profile(monkeypatch)
    values = {"HERMES_CURSOR_DIRECT_KEY_FILE": r"C:\secrets\cursor-direct.key"}
    monkeypatch.setattr(module, "_dotenv_value", lambda name: values.get(name, ""))
    monkeypatch.delenv("HERMES_CURSOR_DIRECT_AUTOSTART")

    assert module._direct_runtime_autostart_requested() is True


def test_cli_runtime_hydrates_only_direct_path_contract(monkeypatch) -> None:
    module, _, _ = _cursor_profile(monkeypatch)
    values = {
        "HERMES_CURSOR_DIRECT_NODE": r"C:\Program Files\nodejs\node.exe",
        "HERMES_CURSOR_DIRECT_KEY_FILE": r"C:\secrets\cursor-direct.key",
        "CURSOR_ACCESS_TOKEN_FILE": r"C:\secrets\cursor-access.token",
        "CURSOR_REFRESH_TOKEN_FILE": r"C:\secrets\cursor-refresh.token",
        "CURSOR_ACCESS_TOKEN": "must-not-be-read",
        "CURSOR_API_KEY": "must-not-be-read",
    }
    monkeypatch.setattr(module, "_dotenv_value", lambda name: values.get(name, ""))
    env = {}

    assert module._hydrate_runtime_env(env) is env
    assert env["HERMES_CURSOR_DIRECT_NODE"].endswith("node.exe")
    assert env["HERMES_CURSOR_DIRECT_KEY_FILE"].endswith("cursor-direct.key")
    assert env["CURSOR_ACCESS_TOKEN_FILE"].endswith("cursor-access.token")
    assert env["CURSOR_REFRESH_TOKEN_FILE"].endswith("cursor-refresh.token")
    assert "CURSOR_ACCESS_TOKEN" not in env
    assert "CURSOR_API_KEY" not in env


def test_health_reuse_requires_exact_identity_protocol_and_bundle(monkeypatch, tmp_path) -> None:
    module, _, _ = _cursor_profile(monkeypatch)
    env = _direct_env(tmp_path)
    env["HERMES_CURSOR_DIRECT_KEY"] = "local-secret"
    expected_build = module._bundle_build_id(env)

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return json.dumps(
                {
                    "service": "hermes-cursor-direct",
                    "protocol_version": 1,
                    "build": expected_build,
                    "status": "healthy",
                }
            ).encode("utf-8")

    def fake_urlopen(request, **_kwargs):
        assert request.get_header("Authorization") == "Bearer local-secret"
        return Response()

    monkeypatch.setattr(module.urllib.request, "urlopen", fake_urlopen)
    assert module._direct_runtime_health_status(env) == "healthy"
    assert module._direct_runtime_is_healthy(env) is True

    wrong_build = expected_build.replace("a", "b", 1)
    monkeypatch.setattr(module, "_bundle_build_id", lambda _env: wrong_build)
    assert module._direct_runtime_health_status(env) == "foreign"
    assert module._direct_runtime_is_healthy(env) is False


def test_import_uses_only_the_minimal_provider_registry_stub(monkeypatch) -> None:
    module, registry = _load_plugin_module(monkeypatch)
    assert module is not None
    assert list(registry) == ["cursor"]
    assert "providers" in sys.modules
