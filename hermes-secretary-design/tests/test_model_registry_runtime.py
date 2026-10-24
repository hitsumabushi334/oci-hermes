from __future__ import annotations

import copy
import json

import pytest

import runtime.config as runtime_config
from runtime.config import (
    RuntimeSettings,
    normalize_model_provider,
    render_gateway_config,
    render_profile_configs,
    resolve_model_block,
    resolve_service_model_block,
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
        "profile_models": {
            "defaults": {"provider": "opencodex", "model": "default-upstream"},
            "discussion": {"provider": "opencodex", "model": "reasoning-upstream"},
            "cursor_profile": {"provider": "cursor", "model": "cursor-upstream"},
            "discussion_moa": {
                "moa": {
                    "reference_models": [
                        {"provider": "opencodex", "model": "ref-a"},
                        {"provider": "cursor", "model": "ref-b"},
                    ],
                    "aggregator": {"provider": "opencodex", "model": "agg"},
                },
            },
        },
        # Smart approvals guardian (config/approvals.yml reviewer_service).
        "service_models": {
            "approval_reviewer": {"provider": "opencodex", "model": "default-upstream"},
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


def test_unlisted_profile_uses_profile_models_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_registry(monkeypatch, profile_ids=("general", "new_profile"))

    assert resolve_model_block("new_profile") == {
        "default": "default-upstream",
        "provider": "opencodex",
        "base_url": "http://127.0.0.1:10100/v1",
        "api_mode": "codex_responses",
    }


def test_profile_entry_sets_its_own_model(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_registry(monkeypatch)

    assert resolve_model_block("discussion")["default"] == "reasoning-upstream"


def test_changing_one_profile_model_leaves_other_profiles_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models = _models_doc()
    models["profile_models"]["discussion"]["model"] = "brand-new-model"  # type: ignore[index]
    _patch_registry(monkeypatch, profile_ids=("general", "discussion"), models=models)

    rendered = render_profile_configs(_settings())

    assert rendered["discussion"]["model"]["default"] == "brand-new-model"
    assert rendered["general"]["model"]["default"] == "default-upstream"


def test_profile_with_unknown_provider_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    models = _models_doc()
    models["profile_models"]["discussion"]["provider"] = "openrouter"  # type: ignore[index]
    _patch_registry(monkeypatch, models=models)

    with pytest.raises(ValueError, match="model provider"):
        resolve_model_block("discussion")


def test_moa_profile_selects_the_moa_provider_with_its_own_preset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_registry(monkeypatch, profile_ids=("general", "discussion_moa"))

    config = render_profile_configs(_settings())["discussion_moa"]

    assert config["model"] == {"provider": "moa", "default": "discussion_moa"}
    assert config["moa"] == {
        "default_preset": "discussion_moa",
        "presets": {
            "discussion_moa": {
                "reference_models": [
                    {"provider": "opencodex", "model": "ref-a"},
                    {"provider": "cursor", "model": "ref-b"},
                ],
                "aggregator": {"provider": "opencodex", "model": "agg"},
            },
        },
    }


@pytest.mark.parametrize(
    "path",
    [("reference_models", 0), ("reference_models", 1), ("aggregator", None)],
)
def test_each_moa_slot_is_independently_configurable(
    monkeypatch: pytest.MonkeyPatch,
    path: tuple[str, int | None],
) -> None:
    models = _models_doc()
    moa = models["profile_models"]["discussion_moa"]["moa"]  # type: ignore[index]
    key, index = path
    slot = moa[key] if index is None else moa[key][index]
    slot["model"] = "swapped"
    _patch_registry(monkeypatch, profile_ids=("general", "discussion_moa"), models=models)

    preset = render_profile_configs(_settings())["discussion_moa"]["moa"]["presets"]["discussion_moa"]
    rendered_models = [ref["model"] for ref in preset["reference_models"]] + [preset["aggregator"]["model"]]

    assert rendered_models.count("swapped") == 1


def test_moa_slot_with_unknown_provider_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    models = _models_doc()
    models["profile_models"]["discussion_moa"]["moa"]["aggregator"]["provider"] = "openrouter"  # type: ignore[index]
    _patch_registry(monkeypatch, profile_ids=("general", "discussion_moa"), models=models)

    with pytest.raises(ValueError, match="model provider"):
        render_profile_configs(_settings())


def test_moa_without_reference_models_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    models = _models_doc()
    models["profile_models"]["discussion_moa"]["moa"]["reference_models"] = []  # type: ignore[index]
    _patch_registry(monkeypatch, profile_ids=("general", "discussion_moa"), models=models)

    with pytest.raises(ValueError, match="reference_models"):
        render_profile_configs(_settings())


def test_service_model_is_set_directly(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_registry(monkeypatch)

    block = resolve_service_model_block("approval_reviewer")

    assert block["default"] == "default-upstream"
    assert block["provider"] == "opencodex"


def test_checked_in_registry_renders_every_profile_from_profile_models() -> None:
    models = runtime_config.load_models_doc()
    entries = models["profile_models"]
    rendered = render_profile_configs(_settings())

    for profile_id, config in rendered.items():
        entry = entries.get(profile_id, entries["defaults"])
        if "moa" in entry:
            preset = config["moa"]["presets"][profile_id]
            assert preset["reference_models"] == entry["moa"]["reference_models"], profile_id
            assert preset["aggregator"] == entry["moa"]["aggregator"], profile_id
        else:
            assert config["model"]["provider"] == entry["provider"], profile_id
            assert config["model"]["default"] == entry["model"], profile_id


def test_cursor_profile_resolves_cursor_provider(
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
