from __future__ import annotations

import copy
import json

import pytest

import runtime.config as runtime_config
from runtime.config import (
    RuntimeSettings,
    effective_model_policy,
    normalize_model_provider,
    render_gateway_config,
    render_profile_configs,
    resolve_model_block,
)


def _models_doc() -> dict[str, object]:
    return {
        "schema_version": "3.0.0",
        "providers": {
            "opencodex": {
                "type": "hermes_model_provider_plugin",
                "enabled": True,
                "plugin_name": "opencodex",
                "api_mode": "codex_responses",
                "base_url": "http://127.0.0.1:10100/v1",
                "api_key_env": "HERMES_OPENCODEX_KEY",
            },
            "cursor": {
                "type": "hermes_model_provider_plugin",
                "enabled": True,
                "plugin_name": "cursor",
                "api_mode": "chat_completions",
                "base_url": "http://127.0.0.1:8764/v1",
                "api_key_env": "HERMES_CURSOR_DIRECT_KEY",
            },
        },
        "model_aliases": {
            "opencodex-default@1": {
                "provider_id": "opencodex",
                "upstream_model": "default-upstream",
            },
            "opencodex-reasoning@1": {
                "provider_id": "opencodex",
                "upstream_model": "reasoning-upstream",
            },
            "cursor-model-composer-2-5@1": {
                "provider_id": "cursor",
                "upstream_model": "cursor-upstream",
            },
        },
        "profile_model_defaults": {
            "default_alias": "opencodex-default@1",
            "selectable_aliases": [
                "opencodex-default@1",
                "opencodex-reasoning@1",
                "cursor-model-composer-2-5@1",
            ],
            "interactive_fallback": "explicit_user_confirmation",
            "nested": {"default": True},
        },
        "profile_model_overrides": {
            "discussion": {
                "default_alias": "opencodex-reasoning@1",
                "nested": {"override": True},
            },
            "cursor_profile": {
                "default_alias": "cursor-model-composer-2-5@1",
            },
        },
        # Smart approvals guardian (config/approvals.yml reviewer_service).
        "service_models": {
            "approval_reviewer": {"default_alias": "opencodex-default@1"},
        },
    }


def _profiles_doc(*profile_ids: str) -> dict[str, object]:
    profiles: dict[str, dict[str, object]] = {}
    for profile_id in profile_ids:
        profiles[profile_id] = {
            "display_name": profile_id,
            "toolset_policy": profile_id,
        }
    return {"profiles": profiles}


def _toolsets_doc(*profile_ids: str) -> dict[str, object]:
    return {
        "toolset_catalog": {
            "secretary_current_datetime": {
                "kind": "hermes_plugin",
                "plugin": "secretary_time",
            },
            "secretary_bridge": {
                "kind": "hermes_plugin",
                "plugin": "secretary_bridge",
            },
            "clarify": {"kind": "hermes_builtin"},
        },
        "profile_toolsets": {
            profile_id: {
                "allow": ["clarify", "secretary_current_datetime"],
                "disabled_tools": ["terminal", "file"],
            }
            for profile_id in profile_ids
        },
    }


def _settings() -> RuntimeSettings:
    return RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
    )


def _patch_registry(
    monkeypatch: pytest.MonkeyPatch,
    *,
    profile_ids: tuple[str, ...] = ("general", "discussion", "cursor_profile"),
    models: dict[str, object] | None = None,
) -> None:
    monkeypatch.setattr(
        runtime_config,
        "load_models_doc",
        lambda: copy.deepcopy(models if models is not None else _models_doc()),
    )
    monkeypatch.setattr(
        runtime_config,
        "load_profiles_doc",
        lambda: _profiles_doc(*profile_ids),
    )
    monkeypatch.setattr(
        runtime_config,
        "load_toolsets_doc",
        lambda: _toolsets_doc(*profile_ids),
    )


def test_new_profile_inherits_registry_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    models = _models_doc()
    models["profile_model_overrides"] = {}
    _patch_registry(monkeypatch, profile_ids=("general", "new_profile"), models=models)

    policy = effective_model_policy("new_profile")
    block = resolve_model_block("new_profile")

    assert policy["default_alias"] == "opencodex-default@1"
    assert block == {
        "default": "default-upstream",
        "provider": "opencodex",
        "base_url": "http://127.0.0.1:10100/v1",
        "api_mode": "codex_responses",
    }


def test_discussion_override_resolves_reasoning_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_registry(monkeypatch)

    assert resolve_model_block("discussion")["default"] == "reasoning-upstream"
    assert effective_model_policy("discussion")["nested"] == {
        "default": True,
        "override": True,
    }


def test_cursor_alias_override_resolves_cursor_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_registry(monkeypatch)

    block = resolve_model_block("cursor_profile")

    assert block["provider"] == "cursor"
    assert block["base_url"] == "http://127.0.0.1:8764/v1"
    assert block["api_mode"] == "chat_completions"
    assert block["default"] == "cursor-upstream"


@pytest.mark.parametrize("provider", ["", "curor", "foo", "openai", "anthropic", "openrouter"])
def test_unknown_or_empty_provider_fails_closed(provider: str) -> None:
    with pytest.raises(ValueError, match="model provider"):
        normalize_model_provider(provider)


@pytest.mark.parametrize("profile_id", ["researcher", "calendar"])
def test_deepseek_profile_resolves_explicit_opencode_go_route(profile_id: str) -> None:
    block = resolve_model_block(profile_id)
    assert block == {
        "default": "opencode-go/deepseek-v4.1-flash",
        "provider": "opencodex",
        "base_url": "http://127.0.0.1:10100/v1",
        "api_mode": "codex_responses",
    }
    assert render_profile_configs(_settings())[profile_id]["model"] == block
    policy = effective_model_policy(profile_id)
    assert policy["default_alias"] in policy["selectable_aliases"]


def test_general_renders_opus_via_claude_subscription_without_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    provider = "claude-subscription-directsdk-experimental"
    provider_config = runtime_config.load_models_doc()["providers"][provider]
    assert provider_config["plugin_name"] == provider
    assert provider_config["auth_type"] == "external_process"
    assert "api_key_env" not in provider_config
    block = resolve_model_block("general")
    assert block == {
        "default": "claude-opus-5-5",
        "provider": provider,
        "base_url": f"process://{provider}",
        "api_mode": "chat_completions",
    }
    assert render_gateway_config(_settings())["model"] == block
    assert render_profile_configs(_settings())["general"]["model"] == block
    policy = effective_model_policy("general")
    assert policy["default_alias"] in policy["selectable_aliases"]


def test_registry_base_url_change_propagates_to_all_opencodex_profiles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models = _models_doc()
    models["providers"]["opencodex"]["base_url"] = "http://127.0.0.1:10101/v1"  # type: ignore[index]
    _patch_registry(
        monkeypatch,
        profile_ids=("general", "discussion", "new_profile"),
        models=models,
    )

    rendered = render_profile_configs(_settings())

    assert {
        rendered[profile_id]["model"]["base_url"]
        for profile_id in ("general", "discussion", "new_profile")
    } == {"http://127.0.0.1:10101/v1"}


def test_dynamic_profile_renders_without_config_py_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_registry(monkeypatch, profile_ids=("general", "calendar", "dynamic"))

    rendered = render_profile_configs(_settings())

    assert set(rendered) == {"general", "calendar", "dynamic"}
    assert rendered["dynamic"]["toolsets"] == ["hermes-cli", "clarify", "secretary_time"]
    assert rendered["dynamic"]["agent"]["disabled_toolsets"] == ["terminal", "file"]


def test_generated_configs_contain_no_vendor_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_registry(monkeypatch)
    gateway = render_gateway_config(_settings())
    profiles = render_profile_configs(_settings())
    rendered = json.dumps({"gateway": gateway, "profiles": profiles})

    assert "super-secret" not in rendered
    assert "api-key-value" not in rendered
    assert "sk-" not in rendered


def test_custom_provider_json_is_ignored_without_legacy_model_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_registry(monkeypatch)
    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
        custom_providers_json='[{"name":"legacy","base_url":"http://127.0.0.1:9999/v1"}]',
    )

    gateway = render_gateway_config(settings)

    assert "custom_providers" not in gateway


def test_from_environment_does_not_require_legacy_model_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "HERMES_MODEL",
        "HERMES_MODEL_PROVIDER",
        "OPENAI_BASE_URL",
        "HERMES_CUSTOM_PROVIDERS_JSON",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DISCORD_GUILD_ID", "guild-1")
    monkeypatch.setenv("DISCORD_GENERAL_CHANNEL_ID", "general-1")
    monkeypatch.setenv("DISCORD_CALENDAR_CHANNEL_ID", "calendar-1")

    settings = RuntimeSettings.from_environment()

    assert settings.model == ""
    assert settings.model_provider == ""
    assert settings.openai_base_url == ""
    assert settings.custom_providers_json == ""
