"""Renderer contracts for Smart approvals, Supermemory, Tool Search and Bot Desktop."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

import runtime.config as runtime_config
from runtime.config import (
    RuntimeSettings,
    load_approvals_doc,
    load_bot_desktop_doc,
    load_memory_doc,
    load_models_doc,
    render_gateway_config,
    render_profile_configs,
    validate_bot_desktop_profiles,
    write_configs,
)
from scripts.validate_artifacts import validate_toolsets

ROOT = Path(__file__).parents[1]
GOVERNANCE_PLUGIN = "secretary_governance"
SUPERMEMORY_PLUGIN = "supermemory"


def _settings() -> RuntimeSettings:
    return RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
    )


@pytest.mark.parametrize("demo", ["0", "1"])
def test_general_artifact_toolset_keeps_isolation_in_both_modes(monkeypatch, demo) -> None:
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", demo)
    profile_configs = render_profile_configs(_settings())
    toolset = "secretary_general_artifacts"
    denied = {"terminal", "file", "browser", "discord_admin", "moa"}
    for config in (render_gateway_config(_settings()), profile_configs["general"]):
        assert toolset in config["toolsets"]
        assert "secretary_artifacts" in config["plugins"]["enabled"]
        disabled = set(config["agent"]["disabled_toolsets"])
        assert denied <= disabled
        assert {"web", "secretary_bridge"}.issubset(disabled) == (demo == "1")
        assert config["code_execution"] == {"mode": "strict"}
        terminal = config["terminal"]
        assert terminal["backend"] == "docker"
        for key in (
            "docker_network",
            "docker_mount_cwd_to_workspace",
            "docker_run_as_host_user",
            "container_persistent",
        ):
            assert terminal[key] is False
    assert denied | {
        "secretary_control_plane", "secretary_calendar", "secretary_mail", "secretary_ops",
    } <= set(profile_configs["general"]["agent"]["disabled_toolsets"])
    assert all(
        toolset not in config["toolsets"]
        for name, config in profile_configs.items()
        if name != "general"
    )


def test_artifact_toolset_is_not_rendered_without_general_allow(monkeypatch) -> None:
    toolsets = runtime_config.load_toolsets_doc()
    toolset = "secretary_general_artifacts"
    toolsets["profile_toolsets"]["general"]["allow"].remove(toolset)
    monkeypatch.setattr(runtime_config, "load_toolsets_doc", lambda: toolsets)

    assert toolset not in render_gateway_config(_settings())["toolsets"]
    assert toolset not in render_profile_configs(_settings())["general"]["toolsets"]


@pytest.mark.parametrize("only_profiles", [["general"], [], "general"])
def test_artifact_toolset_scope_is_enforced(monkeypatch, only_profiles) -> None:
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    toolsets = runtime_config.load_toolsets_doc()
    toolset = "secretary_general_artifacts"
    toolsets["toolset_catalog"][toolset]["only_profiles"] = only_profiles
    toolsets["profile_toolsets"]["researcher"]["allow"].append(toolset)
    monkeypatch.setattr(runtime_config, "load_toolsets_doc", lambda: toolsets)

    with pytest.raises(ValueError, match=f"{toolset}: not permitted by only_profiles"):
        render_profile_configs(_settings())

    profiles = runtime_config.load_profiles_doc()
    errors = []
    validate_toolsets(toolsets, profiles, set(profiles["profiles"]), errors)
    assert any(toolset in error and "only_profiles" in error for error in errors)


@pytest.mark.parametrize("relative_dir", [".", "profiles/ops"])
def test_write_configs_preserves_only_allowlisted_enabled_plugins(tmp_path, relative_dir) -> None:
    config_dir = tmp_path / relative_dir
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / "config.yaml"
    config_path.write_text(
        yaml.safe_dump({"plugins": {"enabled": ["chrome_profiles", "unlisted_plugin"]}}),
        encoding="utf-8",
    )

    write_configs(tmp_path, _settings())

    enabled = yaml.safe_load(config_path.read_text(encoding="utf-8"))["plugins"]["enabled"]
    assert "chrome_profiles" in enabled
    assert "unlisted_plugin" not in enabled
    assert GOVERNANCE_PLUGIN in enabled
    write_configs(tmp_path, _settings())
    assert yaml.safe_load(config_path.read_text(encoding="utf-8"))["plugins"]["enabled"] == enabled


def test_write_configs_keeps_bot_admin_profile_config_updates(tmp_path) -> None:
    # Approved `update` operations write these keys with `hermes config set`;
    # a later re-render must not silently revert them.
    config_path = tmp_path / "profiles" / "ops" / "config.yaml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        yaml.safe_dump(
            {
                "display": {"personality": "concise", "theme": "dark"},
                "agent": {"max_turns": 40, "disabled_toolsets": ["injected"]},
            }
        ),
        encoding="utf-8",
    )

    write_configs(tmp_path, _settings())
    write_configs(tmp_path, _settings())

    rendered = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert rendered["display"]["personality"] == "concise"
    assert rendered["agent"]["max_turns"] == 40
    assert "theme" not in rendered.get("display", {})
    assert "injected" not in rendered["agent"]["disabled_toolsets"]


@pytest.mark.parametrize(
    "existing",
    [
        {"display": {"personality": "Bad Value!"}},
        {"agent": {"max_turns": 0}},
        {"agent": {"max_turns": "40; rm -rf /"}},
    ],
)
def test_write_configs_drops_invalid_profile_config_updates(tmp_path, existing) -> None:
    config_path = tmp_path / "profiles" / "ops" / "config.yaml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(yaml.safe_dump(existing), encoding="utf-8")

    write_configs(tmp_path, _settings())

    rendered = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert "personality" not in rendered.get("display", {})
    assert "max_turns" not in rendered["agent"]


# --- A6 Smart approvals -----------------------------------------------------


def test_approvals_doc_declares_smart_mode_with_fail_closed_unattended_paths() -> None:
    approvals = load_approvals_doc()["approvals"]

    assert approvals["mode"] == "smart"
    assert approvals["cron_mode"] == "deny"
    assert approvals["single_query_mode"] == "deny"
    assert approvals["unattended_mode"] == "deny"
    assert isinstance(approvals["timeout"], int) and approvals["timeout"] > 0
    for glob in ("oci *", "systemctl *", "sudo *", "git push --force*", "rm -rf /*", "curl * | sh"):
        assert glob in approvals["deny"]
    policy = approvals["smart_policy"]
    assert "ESCALATE" in policy
    for topic in ("mail", "secret", "OCI", "systemd", "workspace"):
        assert topic.lower() in policy.lower()


def test_approval_reviewer_resolves_to_a_registered_cheap_service_model() -> None:
    doc = load_approvals_doc()
    service = doc["reviewer_service"]
    models = load_models_doc()

    alias = models["service_models"][service]["default_alias"]
    assert alias in models["model_aliases"]


def test_every_rendered_config_carries_approvals_and_reviewer_without_api_key() -> None:
    gateway = render_gateway_config(_settings())
    profiles = render_profile_configs(_settings())

    for name, config in {"root": gateway, **profiles}.items():
        assert config["approvals"]["cron_mode"] == "deny", name
        assert config["approvals"]["mode"] in {"smart", "manual"}, name
        assert config["command_allowlist"] == [], name
        reviewer = config["auxiliary"]["approval"]
        assert reviewer["provider"] == "opencodex", name
        assert reviewer["model"] == "gemini-3.8-flash", name
        assert reviewer["base_url"] == "http://127.0.0.1:10100/v1", name
        assert reviewer["api_mode"] == "codex_responses", name
        assert "api_key" not in reviewer, name
        assert config["security"]["redact_secrets"] is True, name
    assert gateway["approvals"]["mode"] == "smart"


def test_profile_approval_override_may_only_tighten(monkeypatch: pytest.MonkeyPatch) -> None:
    doc = load_approvals_doc()
    doc["profile_overrides"] = {"general": {"mode": "manual"}}
    monkeypatch.setattr(runtime_config, "load_approvals_doc", lambda: doc)
    assert render_profile_configs(_settings())["general"]["approvals"]["mode"] == "manual"

    loosened = load_approvals_doc()
    loosened["profile_overrides"] = {"general": {"mode": "off"}}
    monkeypatch.setattr(runtime_config, "load_approvals_doc", lambda: loosened)
    with pytest.raises(ValueError, match="stricter"):
        render_profile_configs(_settings())

    other_key = load_approvals_doc()
    other_key["profile_overrides"] = {"general": {"cron_mode": "approve"}}
    monkeypatch.setattr(runtime_config, "load_approvals_doc", lambda: other_key)
    with pytest.raises(ValueError, match="mode"):
        render_profile_configs(_settings())


# --- A5 Supermemory ---------------------------------------------------------


def test_memory_doc_pins_supermemory_plugin_in_versions_lock() -> None:
    memory = load_memory_doc()
    lock = yaml.safe_load((ROOT / "versions.lock.yml").read_text(encoding="utf-8"))

    assert memory["provider"] == "supermemory"
    pin = lock[memory["plugin"]["lock_key"]]
    assert pin["source"] == "supermemoryai/hermes-supermemory"
    assert pin["commit"] == "91405dd00fdf2a0b3515b25c25557598f6793299"
    instructions = memory["shared_container"]["instructions"].lower()
    for forbidden in ("credential", "token", "mail", "calendar", "discord"):
        assert forbidden in instructions


def test_memory_enabled_profiles_render_provider_and_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SECRETARY_INSTALL_SUPERMEMORY", "1")
    profiles = render_profile_configs(_settings())

    general = profiles["general"]
    assert general["memory"]["provider"] == "supermemory"
    assert SUPERMEMORY_PLUGIN in general["plugins"]["enabled"]

    moa = profiles["discussion_moa"]
    assert "memory" not in moa or not moa["memory"].get("provider")
    assert SUPERMEMORY_PLUGIN not in moa["plugins"]["enabled"]


def test_supermemory_json_policy_disables_auto_capture_for_all_profiles(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("SECRETARY_INSTALL_SUPERMEMORY", "1")
    write_configs(tmp_path, _settings())

    def sm(profile_id: str) -> dict:
        return json.loads(
            (tmp_path / "profiles" / profile_id / "supermemory.json").read_text(encoding="utf-8")
        )

    general = sm("general")
    assert general["container_tag"] == "hermes-{identity}"
    assert general["auto_recall"] is True
    assert general["auto_capture"] is False
    assert general["enable_custom_container_tags"] is True
    assert general["custom_containers"] == ["oci-hermes-shared"]
    assert "credential" in general["custom_container_instructions"].lower()
    for profile_id in ("mail", "bot_admin", "ops"):
        assert sm(profile_id)["auto_capture"] is False, profile_id
    # Even INTERNAL profiles must not bypass the explicit-save governance guard.
    assert sm("pi")["auto_capture"] is False
    for profile_dir in (tmp_path / "profiles").iterdir():
        path = profile_dir / "supermemory.json"
        if path.exists():
            assert json.loads(path.read_text(encoding="utf-8"))["auto_capture"] is False
    assert json.loads((tmp_path / "supermemory.json").read_text(encoding="utf-8"))["auto_capture"] is False
    # Isolated profile: no memory provider at all.
    assert not (tmp_path / "profiles" / "discussion_moa" / "supermemory.json").exists()
    root_text = (tmp_path / "supermemory.json").read_text(encoding="utf-8")
    assert "api_key" not in root_text.lower()
    for profile_dir in (tmp_path / "profiles").iterdir():
        path = profile_dir / "supermemory.json"
        if path.exists():
            assert "api_key" not in path.read_text(encoding="utf-8").lower()


def test_supermemory_key_is_scoped_into_memory_enabled_profile_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Multiplexed routed profiles resolve get_secret() from <profile>/.env only;
    # they never fall back to the gateway EnvironmentFile.
    monkeypatch.setenv("SECRETARY_INSTALL_SUPERMEMORY", "1")
    monkeypatch.setenv("SUPERMEMORY_API_KEY", "sm-test-key")
    reviewer_env = tmp_path / "profiles" / "reviewer" / ".env"
    reviewer_env.parent.mkdir(parents=True)
    reviewer_env.write_text("GH_TOKEN=operator\nSUPERMEMORY_API_KEY=stale\n", encoding="utf-8")
    pi_env = tmp_path / "profiles" / "pi" / ".env"
    pi_env.parent.mkdir(parents=True)
    pi_env.write_text("# operator\nOTHER=1\nSUPERMEMORY_API_KEY=old\n", encoding="utf-8")

    write_configs(tmp_path, _settings())

    assert pi_env.read_text(encoding="utf-8") == (
        "# operator\nOTHER=1\nSUPERMEMORY_API_KEY=sm-test-key\n"
    )
    general_env = tmp_path / "profiles" / "general" / ".env"
    assert general_env.read_text(encoding="utf-8") == "SUPERMEMORY_API_KEY=sm-test-key\n"
    if os.name == "posix":
        assert general_env.stat().st_mode & 0o777 == 0o600
    # Isolated profiles must not hold the credential; operator keys stay.
    assert reviewer_env.read_text(encoding="utf-8") == "GH_TOKEN=operator\n"
    assert not (tmp_path / "profiles" / "discussion_moa" / ".env").exists()


def test_supermemory_key_is_removed_from_profiles_when_not_opted_in(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("SECRETARY_INSTALL_SUPERMEMORY", raising=False)
    monkeypatch.setenv("SUPERMEMORY_API_KEY", "sm-test-key")
    pi_env = tmp_path / "profiles" / "pi" / ".env"
    pi_env.parent.mkdir(parents=True)
    pi_env.write_text("OTHER=1\nSUPERMEMORY_API_KEY=old\n", encoding="utf-8")

    write_configs(tmp_path, _settings())

    assert pi_env.read_text(encoding="utf-8") == "OTHER=1\n"
    assert not (tmp_path / "profiles" / "general" / ".env").exists()


def test_unknown_ceiling_is_treated_as_above_internal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SECRETARY_INSTALL_SUPERMEMORY", "1")
    policy = runtime_config.supermemory_profile_settings(
        "dynamic", load_memory_doc(), {"profiles": {"dynamic": {}}}
    )
    assert policy is not None
    assert policy["auto_capture"] is False


# --- B1 / A7 ----------------------------------------------------------------


def test_tool_search_schema_lookups_are_disabled_without_widening_authorization() -> None:
    gateway = render_gateway_config(_settings())
    profiles = render_profile_configs(_settings())

    for config in (gateway, *profiles.values()):
        assert config["tools"]["tool_search"]["enabled"] == "off"
    # Tool Search must not widen authorization: toolsets stay from toolsets.yml.
    assert "tool_search" not in profiles["calendar"]["toolsets"]


def test_bot_desktop_is_rendered_only_for_enabled_profiles() -> None:
    doc = load_bot_desktop_doc()
    profiles = render_profile_configs(_settings())

    for profile_id, config in profiles.items():
        if profile_id in doc["enabled_profiles"]:
            assert config["bot_desktop"] == doc["settings"], profile_id
        else:
            assert "bot_desktop" not in config, profile_id
    assert "bot_desktop" not in render_gateway_config(_settings())


def test_bot_desktop_rejects_unknown_profiles() -> None:
    with pytest.raises(ValueError, match="ghost"):
        validate_bot_desktop_profiles(
            ["general", "researcher"],
            {"enabled_profiles": ["researcher", "ghost"], "settings": {}},
        )
    validate_bot_desktop_profiles(["researcher"], load_bot_desktop_doc())


def test_governance_plugin_is_enabled_everywhere_but_not_a_toolset() -> None:
    gateway = render_gateway_config(_settings())
    profiles = render_profile_configs(_settings())

    assert GOVERNANCE_PLUGIN in gateway["plugins"]["enabled"]
    assert GOVERNANCE_PLUGIN not in gateway["toolsets"]
    for profile_id, config in profiles.items():
        assert GOVERNANCE_PLUGIN in config["plugins"]["enabled"], profile_id
        assert GOVERNANCE_PLUGIN not in config["toolsets"], profile_id
    # discussion_moa declares plugins: [] -> only the hook plugins every home runs.
    assert profiles["discussion_moa"]["plugins"]["enabled"] == [GOVERNANCE_PLUGIN, "secretary_secrets"]
    assert {"secretary_calendar", "secretary_time"} <= set(
        profiles["calendar"]["plugins"]["enabled"]
    )


def test_install_script_installs_pinned_supermemory_only_on_opt_in() -> None:
    text = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    assert 'if [[ "${SECRETARY_INSTALL_SUPERMEMORY:-0}" == "1" ]]; then' in text
    assert '"${HERMES_BIN}" plugins install "${SUPERMEMORY_SOURCE}"' in text
    assert '--ref "${SUPERMEMORY_COMMIT}" --force --yes-deps --no-enable' in text
    assert "SUPERMEMORY_API_KEY=" not in text
    assert text.index("plugins install") < text.index("-m runtime.config --output")


def test_renderer_enables_supermemory_only_when_opted_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default install skips supermemory; renderer must not enable it unless opted in."""
    monkeypatch.delenv("SECRETARY_INSTALL_SUPERMEMORY", raising=False)
    gateway = render_gateway_config(_settings())
    profiles = render_profile_configs(_settings())

    assert SUPERMEMORY_PLUGIN not in gateway["plugins"]["enabled"]
    assert "memory" not in gateway or not gateway.get("memory", {}).get("provider")
    for profile_id, config in profiles.items():
        assert SUPERMEMORY_PLUGIN not in config["plugins"]["enabled"], profile_id
        assert "memory" not in config or not config.get("memory", {}).get("provider"), profile_id

    monkeypatch.setenv("SECRETARY_INSTALL_SUPERMEMORY", "1")
    opted_in = render_profile_configs(_settings())
    assert opted_in["general"]["memory"]["provider"] == "supermemory"
    assert SUPERMEMORY_PLUGIN in opted_in["general"]["plugins"]["enabled"]


def test_runtime_settings_drop_unused_transport_fields() -> None:
    fields = set(RuntimeSettings.__dataclass_fields__)
    assert "gateway_base_url" not in fields
    assert "cursor_direct_host" not in fields
    assert "cursor_direct_port" not in fields
