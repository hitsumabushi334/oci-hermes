from __future__ import annotations

import pytest

from runtime import config
from runtime.config import RuntimeSettings, render_gateway_config, render_profile_configs


@pytest.mark.parametrize(
    ("general_channel_id", "expected_home"),
    [("general-1", "general-1"), ("", None), ("<general-channel-id>", None)],
)
def test_discord_home_uses_configured_general_channel(general_channel_id, expected_home) -> None:
    gateway = render_gateway_config(RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id=general_channel_id,
        calendar_channel_id="calendar-1",
    ))

    discord = gateway["platforms"].get("discord", {})
    if expected_home is None:
        assert "home_channel" not in discord
    else:
        assert discord["home_channel"] == {
            "platform": "discord",
            "chat_id": expected_home,
            "name": "General",
        }


def test_discord_display_and_unused_plugins_are_configured_in_all_homes() -> None:
    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
    )
    for config in (render_gateway_config(settings), *render_profile_configs(settings).values()):
        assert config["streaming"] == {"enabled": True, "transport": "edit"}
        assert config["display"]["platforms"]["discord"]["tool_progress"] == "all"
        assert set(config["plugins"]["disabled"]) == {"weixin", "hermes-mobile-app-connector"}
        assert not set(config["plugins"]["disabled"]).intersection(config["plugins"]["enabled"])


def test_configured_direct_discord_channels_route_to_profiles() -> None:
    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
        mail_channel_id="mail-1",
        discussion_channel_id="discussion-1",
        worker_channel_id="worker-1",
        bot_admin_channel_id="bot-admin-1",
    )

    gateway = render_gateway_config(settings)
    routes = gateway["profile_routes"]

    assert {
        route["name"]: route["profile"]
        for route in routes
    } == {
        "general-channel": "general",
        "calendar-channel": "calendar",
        "mail-channel": "mail",
        "discussion-channel": "discussion",
        "worker-channel": "worker",
        "bot-admin-channel": "bot_admin",
    }
    assert gateway["discord"]["allowed_channels"] == [
        "general-1",
        "calendar-1",
        "mail-1",
        "discussion-1",
        "worker-1",
        "bot-admin-1",
    ]
    assert gateway["discord"]["free_response_channels"] == [
        "general-1",
        "calendar-1",
        "mail-1",
        "discussion-1",
        "worker-1",
        "bot-admin-1",
    ]


def test_research_route_is_mention_free_unless_overridden(tmp_path, monkeypatch) -> None:
    routes = tmp_path / "discord-routes.yml"
    routes.write_text(
        "routes:\n"
        "  - {name: research, chat_id: '123', profile: researcher}\n"
        "  - {name: disabled, chat_id: '456', profile: researcher, enabled: false}\n"
        "  - {name: other, chat_id: '789', profile: librarian}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "DISCORD_ROUTES_PATH", routes)

    default = config.render_gateway_config(RuntimeSettings("guild", "general", "calendar"))
    assert default["discord"]["require_mention"] is True
    assert default["discord"]["free_response_channels"] == ["general", "calendar", "123"]
    assert default["discord"]["allowed_channels"] == ["general", "calendar", "123", "789"]
    assert default["profile_routes"][2]["profile"] == "researcher"

    override = config.render_gateway_config(RuntimeSettings(
        "guild", "general", "calendar", free_response_channel_ids=("general",),
    ))
    assert override["discord"]["free_response_channels"] == ["general"]


def test_placeholder_direct_channel_ids_are_omitted() -> None:
    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        general_channel_id="general-1",
        calendar_channel_id="calendar-1",
        mail_channel_id="<mail-channel-id>",
        discussion_channel_id="<discussion-channel-id>",
        worker_channel_id="<worker-channel-id>",
        bot_admin_channel_id="<bot-admin-channel-id>",
    )

    gateway = render_gateway_config(settings)

    assert gateway["profile_routes"] == [
        {
            "name": "general-channel",
            "platform": "discord",
            "guild_id": "guild-1",
            "chat_id": "general-1",
            "profile": "general",
            "enabled": True,
        },
        {
            "name": "calendar-channel",
            "platform": "discord",
            "guild_id": "guild-1",
            "chat_id": "calendar-1",
            "profile": "calendar",
            "enabled": True,
        },
    ]
    assert gateway["discord"]["allowed_channels"] == ["general-1", "calendar-1"]


def test_pi_channel_environment_value_does_not_create_direct_route(monkeypatch) -> None:
    monkeypatch.setenv("DISCORD_GUILD_ID", "guild-1")
    monkeypatch.setenv("DISCORD_GENERAL_CHANNEL_ID", "general-1")
    monkeypatch.setenv("DISCORD_CALENDAR_CHANNEL_ID", "calendar-1")
    monkeypatch.setenv("DISCORD_PI_CHANNEL_ID", "junk-pi-channel")

    gateway = render_gateway_config(RuntimeSettings.from_environment())

    assert all(route["profile"] != "pi" for route in gateway["profile_routes"])
    assert "junk-pi-channel" not in gateway["discord"]["allowed_channels"]
