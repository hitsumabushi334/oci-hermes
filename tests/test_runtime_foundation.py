from __future__ import annotations

import builtins
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from runtime.config import (
    RuntimeSettings,
    list_profile_ids,
    load_toolsets_doc,
    normalize_model_provider,
    parse_custom_providers,
    render_gateway_config,
    render_profile_configs,
    resolve_model_block,
    write_configs,
)
from runtime.preflight import PreflightError, validate_environment
from runtime.router import RouterError, SpecialistMessenger

_ORIGINAL_IMPORT = builtins.__import__


class FakeRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], float]] = []
        self.output = "明日の予定は10:00です。"

    def __call__(self, argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        self.calls.append((argv, timeout))
        query_file = Path(argv[-1])
        assert query_file.read_text(encoding="utf-8") == "明日の予定を確認して"
        return subprocess.CompletedProcess(argv, 0, stdout=self.output, stderr="")


def _profiles_document() -> dict:
    return {
        "profiles": {
            "general": {
                "allowed_targets": ["calendar", "researcher"],
                "classification_ceiling": "CONFIDENTIAL",
            },
            "calendar": {
                "allowed_initiators": ["general"],
                "classification_ceiling": "CONFIDENTIAL",
            },
            "researcher": {
                "allowed_initiators": ["general"],
                "classification_ceiling": "CONFIDENTIAL",
            },
            "mail": {
                "allowed_initiators": ["briefing"],
                "classification_ceiling": "CONFIDENTIAL",
            },
            "briefing": {
                "allowed_targets": ["mail"],
                "classification_ceiling": "CONFIDENTIAL",
            },
            "discussion_moa": {
                "allowed_initiators": ["discussion"],
                "classification_ceiling": "INTERNAL",
            },
            "discussion": {
                "allowed_targets": ["discussion_moa"],
                "classification_ceiling": "CONFIDENTIAL",
            },
        }
    }


def test_specialist_messenger_uses_official_bot_chat_cli() -> None:
    runner = FakeRunner()
    messenger = SpecialistMessenger(
        caller_profile_id="general",
        profiles_document=_profiles_document(),
        hermes_bin="hermes-test",
        runner=runner,
        timeout=7,
    )

    result = messenger.send(target="calendar", message="明日の予定を確認して")

    assert result["success"] is True
    assert result["target"] == "calendar"
    assert result["status"] == "completed"
    assert result["output"] == "明日の予定は10:00です。"
    argv, timeout = runner.calls[0]
    assert argv == [
        "hermes-test",
        "-p",
        "calendar",
        "chat",
        "--in",
        "~",
        "-c",
        "Bot Chat",
        "--create-if-missing",
        "-Q",
        "--query-file",
        argv[-1],
    ]
    assert timeout == 7
    assert "/v1/runs" not in " ".join(argv)


def test_specialist_messenger_loads_policy_and_denies_sibling_without_initiator() -> None:
    messenger = SpecialistMessenger(
        caller_profile_id="discussion",
        profiles_document=_profiles_document(),
        runner=FakeRunner(),
    )

    with pytest.raises(RouterError, match="not allowed"):
        messenger.send(target="calendar", message="x")


def test_specialist_messenger_rejects_empty_message_and_transport_urls() -> None:
    messenger = SpecialistMessenger(
        caller_profile_id="general",
        profiles_document=_profiles_document(),
        runner=FakeRunner(),
    )
    with pytest.raises(RouterError, match="non-empty"):
        messenger.send(target="calendar", message=" ")
    with pytest.raises(RouterError, match="URL"):
        messenger.send(target="calendar", message="x", base_url="http://evil")


def test_specialist_messenger_rejects_discussion_moa_as_caller() -> None:
    messenger = SpecialistMessenger(
        caller_profile_id="discussion_moa",
        profiles_document=_profiles_document(),
        runner=FakeRunner(),
    )
    with pytest.raises(RouterError, match="discussion_moa"):
        messenger.send(target="calendar", message="x")


def test_runtime_config_contains_registry_profiles_and_minimal_routes() -> None:
    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
        api_key="api-key",
    )

    gateway = render_gateway_config(settings)
    profiles = render_profile_configs(settings)

    assert gateway["gateway"]["multiplex_profiles"] is True
    assert {
        "secretary_time",
        "secretary_calendar",
        "secretary_bridge",
    } <= set(gateway["plugins"]["enabled"])
    profile_routes = gateway["profile_routes"]
    assert {route["name"]: route["profile"] for route in profile_routes} == {
        "general-channel": "general",
        "calendar-channel": "calendar",
    }
    assert gateway["gateway"]["profile_routes"] == profile_routes
    assert set(gateway["discord"]["allowed_channels"]) == {"general-1", "calendar-1"}
    assert gateway["discord"]["require_mention"] is True
    assert gateway["discord"]["free_response_channels"] == [
        "general-1",
        "calendar-1",
    ]
    assert {
        "general",
        "calendar",
        "mail",
        "researcher",
        "discussion",
        "discussion_moa",
        "analysis",
        "librarian",
        "briefing",
        "ops",
        "bot_admin",
        "pi",
    } <= set(profiles)
    assert gateway["model"] == {
        "default": "claude-opus-5-5",
        "provider": "claude-subscription-directsdk-experimental",
        "base_url": "process://claude-subscription-directsdk-experimental",
        "api_mode": "chat_completions",
    }
    assert profiles["general"]["toolsets"] == [
        "hermes-cli",
        "clarify",
        "memory",
        "session_search",
        "todo",
        "secretary_time",
        "secretary_bridge",
        "secretary_reference_read",
        "web",
        "code_execution",
        "secretary_general_artifacts",
    ]
    assert profiles["calendar"]["toolsets"] == [
        "hermes-cli",
        "secretary_escalation",
        "clarify",
        "secretary_time",
        "secretary_calendar",
    ]
    assert profiles["researcher"]["toolsets"] == [
        "hermes-cli",
        "secretary_escalation",
        "secretary_time",
        "web",
        "secretary_research_browser",
        "secretary_social_search",
        "secretary_attachment_read",
        "secretary_reference_read",
    ]
    assert {
        "terminal",
        "file",
        "browser",
        "discord_admin",
        "moa",
    } <= set(profiles["general"]["agent"]["disabled_toolsets"])
    assert {
        "terminal",
        "file",
        "browser",
        "web",
        "discord_admin",
        "code_execution",
        "moa",
    } <= set(profiles["calendar"]["agent"]["disabled_toolsets"])
    assert {
        "terminal",
        "file",
        "discord_admin",
        "code_execution",
        "moa",
    } <= set(profiles["researcher"]["agent"]["disabled_toolsets"])
    assert gateway["terminal"]["backend"] == "docker"
    assert profiles["general"]["terminal"]["backend"] == "docker"
    assert gateway["terminal"]["docker_network"] is False
    assert profiles["general"]["terminal"]["docker_network"] is False
    assert "terminal" in gateway["agent"]["disabled_toolsets"]
    assert "web" not in gateway["agent"]["disabled_toolsets"]
    assert "code_execution" not in gateway["agent"]["disabled_toolsets"]
    assert gateway["agent"]["bot_mode_protocol"] is True
    assert gateway["kanban"]["dispatch_in_gateway"] is True
    assert "custom_providers" not in gateway
    assert json.dumps(gateway, ensure_ascii=False).find("api-key") == -1


def test_runtime_config_only_enables_catalog_plugins(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Plugins not listed in toolsets.yml are not auto-enabled."""
    plugin_dir = tmp_path / "plugins" / "secretary_test"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.yaml").write_text(
        "name: secretary_test\nversion: 1.0.0\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
        api_key="api-key",
    )

    gateway = render_gateway_config(settings)

    assert "secretary_test" not in gateway["plugins"]["enabled"]


def test_runtime_config_enables_catalog_plugin_from_deployed_hermes_home(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A deployed plugin that is also in toolsets.yml gets enabled."""
    plugin_dir = tmp_path / "plugins" / "secretary_test"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.yaml").write_text(
        "name: secretary_test\nversion: 1.0.0\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    catalog_toolsets = load_toolsets_doc()
    catalog_toolsets["toolset_catalog"]["secretary_test"] = {
        "kind": "hermes_plugin",
        "plugin": "secretary_test",
    }
    monkeypatch.setattr(
        "runtime.config.load_toolsets_doc", lambda _dir=None: catalog_toolsets
    )

    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
        api_key="api-key",
    )

    gateway = render_gateway_config(settings)

    assert "secretary_test" in gateway["plugins"]["enabled"]


def test_free_response_channels_default_from_channel_ids() -> None:
    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
    )
    gateway = render_gateway_config(settings)
    assert gateway["discord"]["free_response_channels"] == ["general-1", "calendar-1"]
    assert gateway["discord"]["auto_thread"] is True
    assert gateway["discord"]["free_response_auto_thread"] is True


def test_free_response_channels_env_override(monkeypatch) -> None:
    monkeypatch.setenv("DISCORD_GUILD_ID", "guild-1")
    monkeypatch.setenv("DISCORD_GENERAL_CHANNEL_ID", "general-1")
    monkeypatch.setenv("DISCORD_CALENDAR_CHANNEL_ID", "calendar-1")
    monkeypatch.delenv("DISCORD_FREE_RESPONSE_CHANNELS", raising=False)

    default_settings = RuntimeSettings.from_environment()
    assert default_settings.free_response_channel_ids is None
    assert render_gateway_config(default_settings)["discord"]["free_response_channels"] == [
        "general-1",
        "calendar-1",
    ]

    monkeypatch.setenv("DISCORD_FREE_RESPONSE_CHANNELS", " general-1 , extra-9 , ")
    override_settings = RuntimeSettings.from_environment()
    assert override_settings.free_response_channel_ids == ("general-1", "extra-9")
    assert render_gateway_config(override_settings)["discord"]["free_response_channels"] == [
        "general-1",
        "extra-9",
    ]

    monkeypatch.setenv("DISCORD_FREE_RESPONSE_CHANNELS", "   ")
    blank_settings = RuntimeSettings.from_environment()
    assert blank_settings.free_response_channel_ids is None
    assert render_gateway_config(blank_settings)["discord"]["free_response_channels"] == [
        "general-1",
        "calendar-1",
    ]

def test_render_gateway_config_applies_explicit_legacy_override() -> None:
    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
        model="legacy-model",
        model_provider="custom",
        openai_base_url="http://127.0.0.1:8000/v1",
        custom_providers_json=(
            '[{"name":"local","base_url":"http://127.0.0.1:9000/v1","key_env":"LOCAL_API_KEY"}]'
        ),
    )

    gateway = render_gateway_config(settings)

    assert gateway["model"] == {
        "default": "legacy-model",
        "provider": "opencodex",
        "base_url": "http://127.0.0.1:8000/v1",
        "api_mode": "codex_responses",
    }
    assert gateway["custom_providers"] == [
        {
            "name": "local",
            "base_url": "http://127.0.0.1:9000/v1",
            "key_env": "LOCAL_API_KEY",
            "api_mode": "chat_completions",
        }
    ]


def test_write_configs_never_embeds_secrets(tmp_path: Path) -> None:
    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
        api_key="super-secret-api-key",
        model="gpt-4o-mini",
        model_provider="openai-api",
        openai_base_url="http://127.0.0.1:8000/v1",
    )

    write_configs(tmp_path, settings)

    gateway_yaml = (tmp_path / "config.yaml").read_text(encoding="utf-8")
    assert "super-secret-api-key" not in gateway_yaml
    profile_parsed = yaml.safe_load(
        (tmp_path / "profiles" / "calendar" / "config.yaml").read_text(encoding="utf-8")
    )
    assert profile_parsed["model"]["default"] == "gpt-4o-mini"
    assert profile_parsed["model"]["provider"] == "opencodex"




def test_parse_custom_providers_rejects_invalid_payload() -> None:
    assert parse_custom_providers("") == []
    with pytest.raises(ValueError, match="JSON array"):
        parse_custom_providers('{"name":"local"}')
    with pytest.raises(ValueError, match="name and base_url"):
        parse_custom_providers('[{"name":"local"}]')


def test_registry_model_provider_defaults_to_general_policy() -> None:
    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
    )

    gateway = render_gateway_config(settings)
    profiles = render_profile_configs(settings)

    assert gateway["model"]["provider"] == "claude-subscription-directsdk-experimental"
    assert gateway["model"]["default"] == "claude-opus-5-5"
    assert profiles["general"]["model"]["provider"] == "claude-subscription-directsdk-experimental"
    assert profiles["calendar"]["model"]["provider"] == "opencodex"


def test_write_configs_profile_configs_use_registry_models(tmp_path: Path) -> None:
    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
    )

    write_configs(tmp_path, settings)

    for profile_id in (
        "general",
        "calendar",
        "mail",
        "researcher",
        "discussion",
        "discussion_moa",
        "analysis",
        "librarian",
        "briefing",
        "ops",
        "worker",
    ):
        if profile_id not in render_profile_configs(settings):
            continue
        parsed = yaml.safe_load(
            (tmp_path / "profiles" / profile_id / "config.yaml").read_text(encoding="utf-8")
        )
        assert parsed["model"] == resolve_model_block(profile_id)


def test_write_configs_exposes_deployed_router_to_the_routed_general_home(tmp_path: Path) -> None:
    source = tmp_path / "plugins" / "secretary_router"
    source.mkdir(parents=True)
    manifest = source / "plugin.yaml"
    manifest.write_text("name: secretary_router\n", encoding="utf-8")
    settings = RuntimeSettings("guild-1", "general-1", "calendar-1")

    write_configs(tmp_path, settings)
    write_configs(tmp_path, settings)

    profile_plugins = tmp_path / "profiles" / "general" / "plugins"
    assert (profile_plugins / source.name / manifest.name).resolve() == manifest
    assert not (tmp_path / "profiles" / "calendar" / "plugins" / source.name).exists()


def test_write_configs_reconciles_enabled_bundled_plugins(tmp_path: Path) -> None:
    plugins_dir = tmp_path / "plugins"
    names = ("secretary_calendar", "secretary_time", "secretary_governance", "weixin", "unconfigured")
    for name in names:
        source = plugins_dir / name
        source.mkdir(parents=True)
        (source / "plugin.yaml").write_text(f"name: {name}\n", encoding="utf-8")
    settings = RuntimeSettings("guild-1", "general-1", "calendar-1")
    calendar = tmp_path / "profiles" / "calendar" / "plugins"
    moa = tmp_path / "profiles" / "discussion_moa" / "plugins"
    local = calendar / "unconfigured"
    local.mkdir(parents=True)
    (local / "notes.txt").touch()

    write_configs(tmp_path, settings)

    for name in names[:3]:
        assert (calendar / name / "plugin.yaml").resolve() == plugins_dir / name / "plugin.yaml"
    assert (moa / "secretary_governance" / "plugin.yaml").resolve() == (
        plugins_dir / "secretary_governance" / "plugin.yaml"
    )
    for name in ("secretary_calendar", "secretary_time", "weixin", "unconfigured"):
        assert not (moa / name).exists()
    assert not (calendar / "weixin").exists()
    assert (local / "notes.txt").is_file()

    # Move Calendar's link into a profile where it is not enabled and leave a stale link in its place.
    (calendar / "secretary_calendar").rename(moa / "secretary_calendar")
    (calendar / "secretary_time").rename(calendar / "secretary_calendar")
    write_configs(tmp_path, settings)
    write_configs(tmp_path, settings)

    for name in names[:3]:
        assert (calendar / name / "plugin.yaml").resolve() == plugins_dir / name / "plugin.yaml"
    assert not (moa / "secretary_calendar").exists()
    assert (local / "notes.txt").is_file()

    removed_source = plugins_dir / "secretary_calendar"
    (removed_source / "plugin.yaml").unlink()
    removed_source.rmdir()
    write_configs(tmp_path, settings)
    assert not (calendar / "secretary_calendar").is_symlink()
    assert not (calendar / "secretary_calendar").is_junction()


def test_write_configs_removes_disabled_links_to_an_old_home(tmp_path: Path) -> None:
    root = tmp_path / "current"
    profile_plugins = root / "profiles" / "discussion_moa" / "plugins"
    profile_plugins.mkdir(parents=True)
    old_plugins = tmp_path / "old" / "plugins"
    external = tmp_path / "local-plugin"
    for name, destination in {
        "secretary_calendar": old_plugins / "secretary_calendar",
        "secretary_time": old_plugins / "secretary_time",
        "local-plugin": external,
    }.items():
        destination.mkdir(parents=True)
        link = profile_plugins / name
        try:
            link.symlink_to(destination, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            from _winapi import CreateJunction

            CreateJunction(str(destination), str(link))
    (old_plugins / "secretary_time").rmdir()
    (root / "plugins" / "secretary_calendar").mkdir(parents=True)

    write_configs(root, RuntimeSettings("guild-1", "general-1", "calendar-1"))

    assert sorted(p.name for p in profile_plugins.iterdir()) == ["local-plugin"]
    assert (profile_plugins / "local-plugin").resolve() == external.resolve()
    assert (old_plugins / "secretary_calendar").is_dir()


def test_write_configs_links_escalation_only_in_specialists(tmp_path: Path) -> None:
    source = tmp_path / "plugins" / "secretary_escalation"
    source.mkdir(parents=True)
    manifest = source / "plugin.yaml"
    manifest.write_text("name: secretary_escalation\n", encoding="utf-8")
    settings = RuntimeSettings("guild-1", "general-1", "calendar-1")

    write_configs(tmp_path, settings)

    configs = render_profile_configs(settings)
    for profile in ("calendar", "researcher"):
        assert source.name in configs[profile]["plugins"]["enabled"]
        assert (tmp_path / "profiles" / profile / "plugins" / source.name / manifest.name).resolve() == manifest
    assert source.name not in configs["general"]["plugins"]["enabled"]
    assert not (tmp_path / "profiles" / "general" / "plugins" / source.name).exists()


@pytest.mark.parametrize("file_only", [False, True])
def test_write_configs_provisions_opencodex_in_routed_profile_homes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, file_only: bool,
) -> None:
    plugin_path = Path("plugins", "model-providers", "opencodex")
    source = tmp_path / plugin_path
    source.mkdir(parents=True)
    (source / "plugin.yaml").write_text("name: opencodex\n", encoding="utf-8")
    monkeypatch.delenv("HERMES_OPENCODEX_KEY", raising=False)
    monkeypatch.delenv("HERMES_OPENCODEX_KEY_FILE", raising=False)
    if file_only:
        key_file = tmp_path / "placeholder.key"
        key_file.write_text("local-placeholder\n", encoding="utf-8")
        monkeypatch.setenv("HERMES_OPENCODEX_KEY_FILE", str(key_file))
    else:
        monkeypatch.setenv("HERMES_OPENCODEX_KEY", "local-placeholder")
    settings = RuntimeSettings("guild-1", "general-1", "calendar-1")

    write_configs(tmp_path, settings)
    write_configs(tmp_path, settings)

    for profile_id in ("researcher", "calendar"):
        home = tmp_path / "profiles" / profile_id
        assert (home / plugin_path / "plugin.yaml").resolve() == source / "plugin.yaml"
        assert (home / ".env").read_text(encoding="utf-8") == "HERMES_OPENCODEX_KEY=local-placeholder\n"
    general = tmp_path / "profiles" / "general"
    assert not (general / plugin_path).exists()
    assert not (general / ".env").exists()


def test_write_configs_composes_shared_persona_for_every_installed_soul(tmp_path: Path) -> None:
    sources = Path(__file__).resolve().parents[1] / "profiles"
    persona = (sources / "persona.md").read_text(encoding="utf-8").strip()
    settings = RuntimeSettings(discord_guild_id="guild", general_channel_id="general", calendar_channel_id="calendar")

    write_configs(tmp_path, settings)

    homes = [(tmp_path, "general"), *((tmp_path / "profiles" / name, name) for name in list_profile_ids())]
    for home, name in homes:
        deployed = (home / "SOUL.md").read_text(encoding="utf-8")
        assert deployed.count(persona) == 1
        assert deployed.endswith((sources / name / "SOUL.md").read_text(encoding="utf-8"))


def test_write_configs_refreshes_managed_persona_and_preserves_existing_prompt(tmp_path: Path) -> None:
    sources = Path(__file__).resolve().parents[1] / "profiles"
    persona = (sources / "persona.md").read_text(encoding="utf-8").strip()
    target = tmp_path / "profiles" / "calendar" / "SOUL.md"
    target.parent.mkdir(parents=True)
    body = "# Calendar with local instructions\n\nPreserve this operator-edited profile prompt.\n"
    target.write_text(body, encoding="utf-8")
    settings = RuntimeSettings(discord_guild_id="guild", general_channel_id="general", calendar_channel_id="calendar")

    write_configs(tmp_path, settings)
    deployed = target.read_text(encoding="utf-8")
    assert deployed.endswith(body)
    target.write_text(deployed.replace(persona, "Prior shared persona"), encoding="utf-8")

    write_configs(tmp_path, settings)
    assert target.read_text(encoding="utf-8") == deployed
    write_configs(tmp_path, settings)
    assert target.read_text(encoding="utf-8") == deployed


def test_write_configs_replaces_seeded_hermes_souls_with_general_calendar_instructions(tmp_path, monkeypatch):
    hermes_cli = ModuleType("hermes_cli")
    default_soul = ModuleType("hermes_cli.default_soul")
    default_soul.DEFAULT_SOUL_MD = "Seeded Hermes default."
    default_soul.is_legacy_template_soul = lambda body: body.strip() == "Seeded Hermes legacy."
    monkeypatch.setitem(sys.modules, "hermes_cli", hermes_cli)
    monkeypatch.setitem(sys.modules, "hermes_cli.default_soul", default_soul)
    gateway = tmp_path / "SOUL.md"
    gateway.write_text(
        "<!-- shared persona: start -->\nPrior persona\n<!-- shared persona: end -->\n\n"
        + default_soul.DEFAULT_SOUL_MD + "\n",
        encoding="utf-8",
    )
    general = tmp_path / "profiles" / "general" / "SOUL.md"
    general.parent.mkdir(parents=True)
    general.write_text("Seeded Hermes legacy.\n", encoding="utf-8")
    settings = RuntimeSettings("guild", "general", "calendar")

    write_configs(tmp_path, settings)
    write_configs(tmp_path, settings)

    for target in (gateway, general):
        rendered = target.read_text(encoding="utf-8")
        assert "Seeded Hermes" not in rendered
        assert "予約済みホテルのチェックイン時刻" in rendered
        assert "Calendar (`calendar`) に委譲する" in rendered
        assert "`message_specialist` を呼ぶ" in rendered


def test_write_configs_upgrades_stock_general_soul_without_overwriting_local_edits(tmp_path: Path) -> None:
    old = Path(__file__).with_name("fixtures").joinpath("general-soul-before-delegation.md").read_text(encoding="utf-8")
    settings = RuntimeSettings("guild", "general", "calendar")
    gateway = tmp_path / "SOUL.md"
    gateway.write_text(old, encoding="utf-8")
    general = tmp_path / "profiles" / "general" / "SOUL.md"
    general.parent.mkdir(parents=True)
    general.write_text(
        "<!-- shared persona: start -->\nPrior persona\n<!-- shared persona: end -->\n\n" + old,
        encoding="utf-8",
    )

    write_configs(tmp_path, settings)

    for target in (gateway, general):
        rendered = target.read_text(encoding="utf-8")
        assert "Calendar (`calendar`) に委譲する" in rendered
        assert "`general-delegation`" in rendered
    custom = old + "\nKeep this operator instruction.\n"
    general.write_text(custom, encoding="utf-8")

    write_configs(tmp_path, settings)

    assert general.read_text(encoding="utf-8").endswith(custom)


def test_write_configs_installs_general_delegation_skill_for_general_only(tmp_path: Path) -> None:
    relative = Path("skills/general-delegation/SKILL.md")
    source = Path(__file__).resolve().parents[1] / "services" / relative
    settings = RuntimeSettings("guild", "general", "calendar")

    write_configs(tmp_path, settings)

    assert (tmp_path / relative).read_text(encoding="utf-8") == source.read_text(encoding="utf-8")
    installed = list((tmp_path / "profiles").glob(f"*/{relative.as_posix()}"))
    assert installed == [tmp_path / "profiles" / "general" / relative]
    assert installed[0].read_bytes() == source.read_bytes()
    assert "`general-delegation`" in (tmp_path / "profiles/general/SOUL.md").read_text(encoding="utf-8")


def test_write_configs_emits_researcher_profile(tmp_path: Path) -> None:
    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
    )

    write_configs(tmp_path, settings)

    researcher_config = tmp_path / "profiles" / "researcher" / "config.yaml"
    assert researcher_config.is_file()
    parsed = yaml.safe_load(researcher_config.read_text(encoding="utf-8"))
    assert parsed["model"]["provider"] == "opencodex"
    assert parsed["toolsets"] == [
        "hermes-cli",
        "secretary_escalation",
        "secretary_time",
        "web",
        "secretary_research_browser",
        "secretary_social_search",
        "secretary_attachment_read",
        "secretary_reference_read",
    ]


def test_normalize_model_provider_fails_closed_and_maps_legacy_explicitly() -> None:
    for raw in ("", "  ", "curor", "foo", "openai", "anthropic", "openrouter"):
        with pytest.raises(ValueError, match="model provider"):
            normalize_model_provider(raw)
    assert normalize_model_provider("CURSOR") == "cursor"
    assert normalize_model_provider("opencodex") == "opencodex"
    assert normalize_model_provider("OpenAI-API", allow_legacy=True) == "opencodex"
    assert normalize_model_provider("openai-codex", allow_legacy=True) == "opencodex"
    assert normalize_model_provider("custom", allow_legacy=True) == "opencodex"

def test_preflight_rejects_placeholders_and_missing_calendar_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")
    cursor_env = _cursor_preflight_files(tmp_path)
    with pytest.raises(PreflightError, match="DISCORD_BOT_TOKEN"):
        validate_environment(
            {
                "DISCORD_BOT_TOKEN": "",
                "DISCORD_GUILD_ID": "<guild>",
                "DISCORD_GENERAL_CHANNEL_ID": "<general>",
                "DISCORD_CALENDAR_CHANNEL_ID": "<channel>",
                "HERMES_API_KEY": "",
                "HERMES_MODEL": "gpt-4o-mini",
                "GOOGLE_CALENDAR_ID": "primary",
                "GOOGLE_SERVICE_ACCOUNT_JSON": "",
                **cursor_env,
            }
        )


def test_preflight_accepts_service_account_deployment_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")
    result = validate_environment(
        {
            **_base_preflight_env(tmp_path),
            "GOOGLE_SERVICE_ACCOUNT_JSON": "{\"type\":\"service_account\"}",
        }
    )

    assert result["calendar_credentials"] == "inline_json"
    assert result["cursor_direct"] == "not_required"
    assert result["custom_providers_count"] == 0
    assert result["model_provider"] == "claude-subscription-directsdk-experimental"


def _block_authorized_session_import(
    name: str,
    globals: dict | None = None,
    locals: dict | None = None,
    fromlist: tuple[str, ...] = (),
    level: int = 0,
) -> object:
    if name == "google.auth.transport.requests" or (
        fromlist and "AuthorizedSession" in fromlist
    ):
        raise ImportError("No module named 'google.auth.transport.requests'")
    return _ORIGINAL_IMPORT(name, globals, locals, fromlist, level)


def _opencodex_preflight_env() -> dict[str, str]:
    return {"HERMES_OPENCODEX_KEY": "opencodex-local-key"}


def _cursor_preflight_files(tmp_path: Path) -> dict[str, str]:
    key_file = tmp_path / "cursor-direct.key"
    key_file.write_text("bridge-key\n", encoding="utf-8")
    api_key_file = tmp_path / "cursor-api.key"
    api_key_file.write_text("cursor-api\n", encoding="utf-8")
    return {
        "HERMES_CURSOR_DIRECT_KEY_FILE": str(key_file),
        "CURSOR_API_KEY_FILE": str(api_key_file),
        **_opencodex_preflight_env(),
    }


def _base_preflight_env(tmp_path: Path) -> dict[str, str]:
    return {
        "DISCORD_BOT_TOKEN": "discord-token",
        "DISCORD_GUILD_ID": "guild-1",
        "DISCORD_GENERAL_CHANNEL_ID": "general-1",
        "DISCORD_CALENDAR_CHANNEL_ID": "calendar-1",
        "HERMES_API_KEY": "hermes-key",
        "GOOGLE_CALENDAR_ID": "primary",
        **_cursor_preflight_files(tmp_path),
    }


def test_preflight_fake_provider_skips_authorized_session_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(builtins, "__import__", _block_authorized_session_import)
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")

    result = validate_environment(
        {
            **_base_preflight_env(tmp_path),
            "CALENDAR_PROVIDER": "fake",
        }
    )

    assert result["calendar_credentials"] == "fake"


def test_preflight_google_provider_requires_authorized_session_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(builtins, "__import__", _block_authorized_session_import)
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")

    with pytest.raises(PreflightError, match="google-auth\\[requests\\]"):
        validate_environment(
            {
                **_base_preflight_env(tmp_path),
                "GOOGLE_SERVICE_ACCOUNT_JSON": "{\"type\":\"service_account\"}",
            }
        )


def test_preflight_without_cursor_does_not_require_cursor_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")
    env = {
        **_base_preflight_env(tmp_path),
        **_opencodex_preflight_env(),
        "CALENDAR_PROVIDER": "fake",
    }
    # No Cursor Direct credential files are required when no profile resolves to cursor.
    env.pop("HERMES_CURSOR_DIRECT_KEY_FILE", None)
    env.pop("CURSOR_API_KEY_FILE", None)
    env.pop("CURSOR_ACCESS_TOKEN_FILE", None)
    result = validate_environment(env)
    assert result["cursor_direct"] == "not_required"
    assert "opencodex" in str(result["used_model_providers"])
    assert "opencode-go" not in str(result["used_model_providers"]).split(",")
    assert "claude-subscription-directsdk-experimental" in str(result["used_model_providers"])


@pytest.mark.parametrize("key", ["", "  ", "<opencode-go-key>"])
def test_preflight_requires_opencode_go_subscription_key_when_used(tmp_path: Path, key: str) -> None:
    env = {
        **_base_preflight_env(tmp_path),
        "CALENDAR_PROVIDER": "fake",
        "HERMES_MODEL_PROVIDER": "opencode-go",
        "OPENCODE_GO_API_KEY": key,
    }
    with pytest.raises(PreflightError, match="OPENCODE_GO_API_KEY"):
        validate_environment(env)


def test_preflight_only_requires_the_overridden_model_provider(tmp_path: Path) -> None:
    env = {
        **_base_preflight_env(tmp_path),
        "CALENDAR_PROVIDER": "fake",
        "HERMES_MODEL_PROVIDER": "opencodex",
    }
    result = validate_environment(env)

    assert result["used_model_providers"] == "opencodex"
    del env["HERMES_OPENCODEX_KEY"]
    with pytest.raises(PreflightError, match="HERMES_OPENCODEX_KEY"):
        validate_environment(env)


def test_preflight_missing_opencodex_key_fails_when_opencodex_used(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")
    env = dict(_base_preflight_env(tmp_path))
    env["CALENDAR_PROVIDER"] = "fake"
    env.pop("HERMES_OPENCODEX_KEY", None)
    env.pop("HERMES_OPENCODEX_KEY_FILE", None)
    with pytest.raises(PreflightError, match="HERMES_OPENCODEX_KEY"):
        validate_environment(env)


def test_preflight_accepts_opencodex_key_file_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")
    key_file = tmp_path / "opencodex.key"
    key_file.write_text("file-only-key\n", encoding="utf-8")
    env = {
        **_base_preflight_env(tmp_path),
        "CALENDAR_PROVIDER": "fake",
        "HERMES_OPENCODEX_KEY_FILE": str(key_file),
    }
    env.pop("HERMES_OPENCODEX_KEY", None)
    env.pop("HERMES_CURSOR_DIRECT_KEY_FILE", None)
    env.pop("CURSOR_API_KEY_FILE", None)
    result = validate_environment(env)
    assert "opencodex" in str(result["used_model_providers"])


def test_opencodex_plugin_synthesizes_key_from_key_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib.util
    import sys
    import types

    key_file = tmp_path / "opencodex.key"
    key_file.write_text("synthesized-key\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_OPENCODEX_KEY", "")
    monkeypatch.setenv("HERMES_OPENCODEX_KEY_FILE", str(key_file))

    providers_mod = types.ModuleType("providers")
    captured: list[object] = []
    providers_mod.register_provider = captured.append
    base_mod = types.ModuleType("providers.base")

    class ProviderProfile:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

    base_mod.ProviderProfile = ProviderProfile
    monkeypatch.setitem(sys.modules, "providers", providers_mod)
    monkeypatch.setitem(sys.modules, "providers.base", base_mod)

    plugin_path = Path(__file__).resolve().parents[1] / "opencodex" / "provider-plugin" / "opencodex" / "__init__.py"
    module_name = f"opencodex_plugin_test_{id(tmp_path)}"
    spec = importlib.util.spec_from_file_location(module_name, plugin_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert captured, "provider was not registered"
    assert captured[0].kwargs["env_vars"] == ("HERMES_OPENCODEX_KEY",)
    assert captured[0].kwargs["auth_type"] == "api_key"
    assert __import__("os").environ["HERMES_OPENCODEX_KEY"] == "synthesized-key"


def test_preflight_missing_cursor_fails_when_cursor_used(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")
    with pytest.raises(PreflightError, match="HERMES_CURSOR_DIRECT_KEY_FILE"):
        validate_environment(
            {
                **_base_preflight_env(tmp_path),
                **_opencodex_preflight_env(),
                "CALENDAR_PROVIDER": "fake",
                "HERMES_MODEL_PROVIDER": "cursor",
                "HERMES_CURSOR_DIRECT_KEY_FILE": str(tmp_path / "missing.key"),
            }
        )


def test_preflight_openai_api_without_key_accepts_oauth_style(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")

    result = validate_environment(
        {
            **_base_preflight_env(tmp_path),
            "CALENDAR_PROVIDER": "fake",
            "HERMES_MODEL_PROVIDER": "openai-api",
        }
    )

    assert result["model_provider"] == "opencodex"

def test_preflight_custom_provider_without_configuration_accepts_oauth_style(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")

    result = validate_environment(
        {
            **_base_preflight_env(tmp_path),
            "CALENDAR_PROVIDER": "fake",
            "HERMES_MODEL_PROVIDER": "custom",
        }
    )

    assert result["model_provider"] == "opencodex"

def test_preflight_custom_providers_require_key_env_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")

    with pytest.raises(PreflightError, match="LOCAL_API_KEY"):
        validate_environment(
            {
                **_base_preflight_env(tmp_path),
                "CALENDAR_PROVIDER": "fake",
                "HERMES_MODEL_PROVIDER": "custom",
                "HERMES_CUSTOM_PROVIDERS_JSON": (
                    '[{"name":"local","base_url":"http://127.0.0.1:9000/v1",'
                    '"key_env":"LOCAL_API_KEY"}]'
                ),
            }
        )

    result = validate_environment(
        {
            **_base_preflight_env(tmp_path),
            "CALENDAR_PROVIDER": "fake",
            "HERMES_MODEL_PROVIDER": "custom",
            "HERMES_CUSTOM_PROVIDERS_JSON": (
                '[{"name":"local","base_url":"http://127.0.0.1:9000/v1",'
                '"key_env":"LOCAL_API_KEY"}]'
            ),
            "LOCAL_API_KEY": "local-key",
        }
    )

    assert result["custom_providers_count"] == 1

def test_preflight_unknown_legacy_provider_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")
    env = {
        **_base_preflight_env(tmp_path),
        "CALENDAR_PROVIDER": "fake",
        "HERMES_MODEL_PROVIDER": "curor",
    }

    with pytest.raises(PreflightError, match="unknown model provider"):
        validate_environment(env)


def test_preflight_legacy_custom_provider_payload_is_parse_validated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")
    env = {
        **_base_preflight_env(tmp_path),
        "CALENDAR_PROVIDER": "fake",
        "HERMES_CUSTOM_PROVIDERS_JSON": "{}",
    }

    with pytest.raises(PreflightError, match="JSON array"):
        validate_environment(env)

def test_preflight_rejects_unknown_registry_alias(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")
    models_path = Path(__file__).parents[1] / "config" / "models.yml"
    models = yaml.safe_load(models_path.read_text(encoding="utf-8"))
    models["profile_model_defaults"]["default_alias"] = "missing@1"
    monkeypatch.setattr(
        "runtime.preflight.runtime_config.load_models_doc",
        lambda: models,
    )

    with pytest.raises(PreflightError, match="unknown model alias"):
        validate_environment(
            {
                **_base_preflight_env(tmp_path),
                "CALENDAR_PROVIDER": "fake",
            }
        )


def test_preflight_cursor_api_key_helper_still_works(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")

    result = validate_environment(
        {
            **_base_preflight_env(tmp_path),
            "CALENDAR_PROVIDER": "fake",
        }
    )

    assert result["cursor_direct"] == "not_required"


def test_preflight_cursor_oauth_access_token_only_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")
    access_file = tmp_path / "cursor-access.token"
    access_file.write_text("access-token\n", encoding="utf-8")
    env = _base_preflight_env(tmp_path)
    env.pop("CURSOR_API_KEY_FILE")
    env["CURSOR_ACCESS_TOKEN_FILE"] = str(access_file)

    result = validate_environment(
        {
            **env,
            "CALENDAR_PROVIDER": "fake",
        }
    )

    assert result["cursor_direct"] == "not_required"


def test_preflight_cursor_refresh_without_access_token_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")
    refresh_file = tmp_path / "cursor-refresh.token"
    refresh_file.write_text("refresh-token\n", encoding="utf-8")

    with pytest.raises(
        PreflightError,
        match="CURSOR_REFRESH_TOKEN_FILE requires CURSOR_ACCESS_TOKEN_FILE",
    ):
        validate_environment(
            {
                **_base_preflight_env(tmp_path),
                "CALENDAR_PROVIDER": "fake",
                "HERMES_MODEL_PROVIDER": "cursor",
                "CURSOR_REFRESH_TOKEN_FILE": str(refresh_file),
            }
        )


def test_preflight_cursor_both_credentials_conflict_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")
    access_file = tmp_path / "cursor-access.token"
    access_file.write_text("access-token\n", encoding="utf-8")

    with pytest.raises(
        PreflightError,
        match="CURSOR_API_KEY_FILE and CURSOR_ACCESS_TOKEN_FILE cannot both be set",
    ):
        validate_environment(
            {
                **_base_preflight_env(tmp_path),
                "CALENDAR_PROVIDER": "fake",
                "HERMES_MODEL_PROVIDER": "cursor",
                "CURSOR_ACCESS_TOKEN_FILE": str(access_file),
            }
        )


def test_preflight_cursor_neither_credential_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda _name: "/usr/bin/node")
    env = _base_preflight_env(tmp_path)
    env.pop("CURSOR_API_KEY_FILE")

    with pytest.raises(
        PreflightError,
        match="one of CURSOR_API_KEY_FILE, CURSOR_ACCESS_TOKEN_FILE is required",
    ):
        validate_environment(
            {
                **env,
                "CALENDAR_PROVIDER": "fake",
                "HERMES_MODEL_PROVIDER": "cursor",
            }
        )


def test_preflight_accepts_bare_hermes_cursor_direct_node_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runtime.preflight.shutil.which", lambda name: "/usr/bin/node" if name == "node" else None)
    result = validate_environment(
        {
            **_base_preflight_env(tmp_path),
            "CALENDAR_PROVIDER": "fake",
            "HERMES_CURSOR_DIRECT_NODE": "node",
        }
    )
    assert result["cursor_direct"] == "not_required"


def test_specialist_messenger_denies_classification_escalation() -> None:
    messenger = SpecialistMessenger(
        caller_profile_id="ops",
        profiles_document={
            "profiles": {
                "ops": {
                    "allowed_targets": ["calendar"],
                    "classification_ceiling": "INTERNAL",
                },
                "calendar": {
                    "allowed_initiators": ["ops"],
                    "classification_ceiling": "CONFIDENTIAL",
                },
            }
        },
        runner=FakeRunner(),
    )
    with pytest.raises(RouterError, match="exceeds caller ceiling"):
        messenger.send(target="calendar", message="x")


def test_specialist_messenger_default_timeout_matches_policy() -> None:
    messenger = SpecialistMessenger(
        caller_profile_id="general",
        profiles_document=_profiles_document(),
        runner=FakeRunner(),
    )
    assert messenger.timeout == 180.0


def test_specialist_messenger_requires_canonical_policy_file() -> None:
    from runtime import router as router_mod

    messenger_path = router_mod._PACKAGE_ROOT / "policy" / "profiles.yml"
    assert messenger_path.is_file()
    loaded = SpecialistMessenger(caller_profile_id="general")
    assert "calendar" in loaded.profiles_document["profiles"]


def test_specialist_messenger_denies_missing_classification_ceiling() -> None:
    messenger = SpecialistMessenger(
        caller_profile_id="general",
        profiles_document={
            "profiles": {
                "general": {"allowed_targets": ["calendar"]},
                "calendar": {"allowed_initiators": ["general"]},
            }
        },
        runner=FakeRunner(),
    )
    with pytest.raises(RouterError, match="classification is required"):
        messenger.send(target="calendar", message="x")


def test_specialist_messenger_denies_unknown_message_classification() -> None:
    messenger = SpecialistMessenger(
        caller_profile_id="general",
        profiles_document=_profiles_document(),
        runner=FakeRunner(),
    )
    with pytest.raises(RouterError, match="classification is unknown"):
        messenger.send(target="calendar", message="x", classification="SECRET")


def test_missing_message_classification_is_confidential_and_denied_for_internal_target() -> None:
    messenger = SpecialistMessenger(
        caller_profile_id="discussion",
        profiles_document=_profiles_document(),
        runner=FakeRunner(),
    )
    with pytest.raises(RouterError, match="exceeds target ceiling"):
        messenger.send(target="discussion_moa", message="x")


def test_internal_message_is_allowed_when_both_ceilings_permit() -> None:
    runner = FakeRunner()
    messenger = SpecialistMessenger(
        caller_profile_id="discussion",
        profiles_document=_profiles_document(),
        runner=runner,
    )
    result = messenger.send(
        target="discussion_moa",
        message="明日の予定を確認して",
        classification="INTERNAL",
    )
    assert result["success"] is True
    assert result["audit"]["classification"] == "INTERNAL"
    assert result["audit"]["decision"] == "allow"


def test_explicit_blank_classification_is_denied() -> None:
    messenger = SpecialistMessenger(
        caller_profile_id="general",
        profiles_document=_profiles_document(),
        runner=FakeRunner(),
    )
    with pytest.raises(RouterError, match="classification is required") as excinfo:
        messenger.send(target="calendar", message="x", classification="")
    assert excinfo.value.audit["decision"] == "deny"
    with pytest.raises(RouterError, match="classification is required"):
        messenger.send(target="calendar", message="x", classification=None)
