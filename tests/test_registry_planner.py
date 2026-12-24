"""Bot Admin registry planning: pure, validated edits of the policy registry."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1]))

from registry_fixtures import TRAVEL, copy_design_root  # noqa: E402
from runtime.registry import RegistryError, plan_discord_channel, plan_registry  # noqa: E402


def _apply(root: Path, plan) -> None:
    for relative, content in plan.files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(content, encoding="utf-8")


def _validate(root: Path) -> list[str]:
    import importlib.util

    spec = importlib.util.spec_from_file_location("validator_under_test", root / "scripts" / "validate_artifacts.py")
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module.validate_package(root)


def _yaml(root: Path, relative: str) -> dict:
    return yaml.safe_load((root / relative).read_text(encoding="utf-8"))


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    return copy_design_root(tmp_path)


def test_register_profile_updates_every_registry_file_and_validates(root: Path) -> None:
    plan = plan_registry(root, TRAVEL)

    assert set(plan.files) >= {
        "config/profiles.yml",
        "policy/profiles.yml",
        "config/toolsets.yml",
        "config/permissions.yml",
        "policy/permissions.yml",
        "policy/capability-expectations.yml",
        "config/router.yml",
        "policy/callers.yml",
    }
    assert plan.discord_actions == []
    assert "travel" in plan.summary
    assert set(plan.base_hashes) == set(plan.files)
    _apply(root, plan)

    for document in ("config/profiles.yml", "policy/profiles.yml"):
        profile = _yaml(root, document)["profiles"]["travel"]
        assert profile["role"] == "specialist"
        assert profile["allowed_initiators"] == ["general", "worker", "router"]
    assert _yaml(root, "config/toolsets.yml")["profile_toolsets"]["travel"]["allow"] == [
        "clarify",
        "secretary_current_datetime",
    ]
    assert _yaml(root, "config/permissions.yml") == _yaml(root, "policy/permissions.yml")
    assert _yaml(root, "config/router.yml")["candidates"]["travel"] == "旅行の手配・移動の計画"
    assert "travel" in _yaml(root, "policy/callers.yml")["callers"]["router"]["allowed_targets"]
    assert _validate(root) == []


def _secret_profiles(root: Path) -> list[str]:
    from runtime.secret_inbox import load_secret_policy

    doc = _yaml(root, "config/secrets.yml")
    load_secret_policy(doc)  # the /secret plugin must still load it
    return doc["profiles"]


def test_register_offers_the_new_profile_to_secret_commands(root: Path) -> None:
    (root / "config" / "secrets.yml").write_text(
        (root / "config" / "secrets.yml").read_text(encoding="utf-8").replace(
            "allowed_user_ids: []", "allowed_user_ids: ['111']"
        ),
        encoding="utf-8",
    )
    header = (root / "config" / "secrets.yml").read_text(encoding="utf-8").split("schema_version", 1)[0]

    plan = plan_registry(root, TRAVEL)
    _apply(root, plan)

    assert _secret_profiles(root) == ["researcher", "general", "travel"]
    assert _yaml(root, "config/secrets.yml")["allowed_user_ids"] == ["111"]
    # The operator notes in the header survive the rewrite.
    assert (root / "config" / "secrets.yml").read_text(encoding="utf-8").startswith(header)
    assert _validate(root) == []

    _apply(root, plan_registry(root, {"action": "unregister", "profile_id": "travel"}))

    assert _secret_profiles(root) == ["researcher", "general"]


def test_register_skips_secret_commands_for_an_id_discord_cannot_show(root: Path) -> None:
    long_id = "travel_" + "x" * 30  # valid profile id, but over the 32 characters a Discord option holds
    plan = plan_registry(root, {**TRAVEL, "profile_id": long_id})
    _apply(root, plan)

    assert long_id not in _secret_profiles(root)
    assert "/secret" in plan.summary


def test_register_without_router_description_does_not_touch_router(root: Path) -> None:
    candidate = {key: value for key, value in TRAVEL.items() if key != "router_description"}

    plan = plan_registry(root, candidate)
    _apply(root, plan)

    assert "config/router.yml" not in plan.files
    assert "policy/callers.yml" not in plan.files
    assert "router" not in _yaml(root, "policy/profiles.yml")["profiles"]["travel"]["allowed_initiators"]
    assert _validate(root) == []


def test_unregister_removes_profile_router_candidate_and_routes(root: Path) -> None:
    _apply(root, plan_registry(root, TRAVEL))
    _apply(root, plan_discord_channel(root, {"action": "bind", "name": "travel-channel", "channel_id": "123", "profile_id": "travel"}))

    plan = plan_registry(root, {"action": "unregister", "profile_id": "travel"})
    _apply(root, plan)

    for document in ("config/profiles.yml", "policy/profiles.yml"):
        assert "travel" not in _yaml(root, document)["profiles"]
    assert "travel" not in _yaml(root, "config/router.yml")["candidates"]
    assert "travel" not in _yaml(root, "policy/callers.yml")["callers"]["router"]["allowed_targets"]
    assert all(route["profile"] != "travel" for route in _yaml(root, "config/discord-routes.yml")["routes"])
    assert _validate(root) == []


@pytest.mark.parametrize(
    "candidate",
    [
        {**TRAVEL, "profile_id": "calendar"},
        {"action": "unregister", "profile_id": "general"},
        {"action": "unregister", "profile_id": "bot_admin"},
        {"action": "unregister", "profile_id": "not_registered"},
        {"action": "router_add", "profile_id": "bot_admin", "router_description": "管理"},
        {"action": "router_add", "profile_id": "pi", "router_description": "開発"},
        {"action": "router_add", "profile_id": "ops", "router_description": "運用"},
        {**TRAVEL, "toolsets": ["terminal"]},
        {**TRAVEL, "allowed_initiators": ["general", "unknown_bot"]},
        {**TRAVEL, "profile_id": "Travel!"},
        {**TRAVEL, "command": "rm -rf /"},
    ],
)
def test_invalid_or_protected_changes_are_rejected(root: Path, candidate) -> None:
    with pytest.raises(RegistryError):
        plan_registry(root, candidate)


def test_router_add_and_remove_existing_profile(root: Path) -> None:
    _apply(root, plan_registry(root, {"action": "router_remove", "profile_id": "researcher"}))
    assert "researcher" not in _yaml(root, "config/router.yml")["candidates"]
    assert "router" not in _yaml(root, "config/profiles.yml")["profiles"]["researcher"]["allowed_initiators"]
    assert _validate(root) == []

    _apply(root, plan_registry(root, {"action": "router_add", "profile_id": "researcher", "router_description": "調査"}))
    assert _yaml(root, "config/router.yml")["candidates"]["researcher"] == "調査"
    assert "router" in _yaml(root, "policy/profiles.yml")["profiles"]["researcher"]["allowed_initiators"]
    assert _validate(root) == []


def test_channel_create_plans_a_discord_action_and_a_pending_route(root: Path) -> None:
    _apply(root, plan_registry(root, TRAVEL))

    plan = plan_discord_channel(root, {"action": "create", "name": "travel", "profile_id": "travel"})

    assert plan.discord_actions == [{"op": "create", "name": "travel", "route": "travel-channel"}]
    routes = yaml.safe_load(plan.files["config/discord-routes.yml"])["routes"]
    [route] = [item for item in routes if item["name"] == "travel-channel"]
    assert route["profile"] == "travel"
    assert route["chat_id"] == "${created:travel-channel}"


def test_channel_unbind_archives_by_default_and_protects_admin_channel(root: Path) -> None:
    _apply(root, plan_registry(root, TRAVEL))
    _apply(root, plan_discord_channel(root, {"action": "bind", "name": "travel-channel", "channel_id": "123", "profile_id": "travel"}))

    plan = plan_discord_channel(root, {"action": "unbind", "name": "travel-channel"})

    assert plan.discord_actions == [{"op": "archive", "channel_id": "123", "route": "travel-channel"}]
    assert all(route["name"] != "travel-channel" for route in yaml.safe_load(plan.files["config/discord-routes.yml"])["routes"])
    with pytest.raises(RegistryError):
        plan_discord_channel(root, {"action": "unbind", "name": "bot-admin-channel"})
    with pytest.raises(RegistryError):
        plan_discord_channel(root, {"action": "bind", "name": "x-channel", "channel_id": "9", "profile_id": "unknown"})


def test_registry_routes_are_rendered_into_gateway_config(root: Path, monkeypatch) -> None:
    import runtime.config as runtime_config

    _apply(root, plan_registry(root, TRAVEL))
    _apply(root, plan_discord_channel(root, {"action": "bind", "name": "travel-channel", "channel_id": "123", "profile_id": "travel"}))
    monkeypatch.setattr(runtime_config, "DISCORD_ROUTES_PATH", root / "config" / "discord-routes.yml")

    gateway = runtime_config.render_gateway_config(
        runtime_config.RuntimeSettings(discord_guild_id="g", general_channel_id="c", calendar_channel_id="k")
    )

    [route] = [route for route in gateway["profile_routes"] if route["name"] == "travel-channel"]
    assert (route["profile"], route["chat_id"], route["guild_id"]) == ("travel", "123", "g")
    assert "123" in gateway["discord"]["allowed_channels"]
