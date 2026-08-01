from __future__ import annotations

import json

import pytest
from runtime.config import (
    RuntimeSettings,
    render_gateway_config,
    render_profile_configs,
)
from runtime.preflight import PreflightError, validate_environment
from runtime.router import ProfileInvoker, RouterError


class FakeTransport:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict | None]] = []
        self.status_calls = 0

    def request(self, method: str, url: str, body: dict | None = None) -> dict:
        self.calls.append((method, url, body))
        if method == "POST":
            return {"run_id": "run_123", "status": "started"}
        self.status_calls += 1
        if self.status_calls == 1:
            return {"run_id": "run_123", "status": "running"}
        return {
            "run_id": "run_123",
            "status": "completed",
            "output": "明日の予定は10:00です。",
        }


def test_profile_invoker_posts_to_fixed_profile_route_and_polls() -> None:
    transport = FakeTransport()
    invoker = ProfileInvoker(
        base_url="http://127.0.0.1:8642",
        allowed_profiles={"calendar"},
        transport=transport.request,
        poll_interval=0,
    )

    result = invoker.invoke(
        profile_id="calendar",
        task="明日の予定を確認して",
        session_key="discord:channel:123",
    )

    assert result["success"] is True
    assert result["output"] == "明日の予定は10:00です。"
    assert transport.calls[0] == (
        "POST",
        "http://127.0.0.1:8642/p/calendar/v1/runs",
        {"input": "明日の予定を確認して"},
    )


def test_profile_invoker_rejects_unknown_or_unsafe_profile() -> None:
    invoker = ProfileInvoker(
        base_url="http://127.0.0.1:8642",
        allowed_profiles={"calendar"},
        transport=lambda *_args: {},
    )

    with pytest.raises(RouterError, match="not allowed"):
        invoker.invoke(profile_id="mail", task="x")
    with pytest.raises(RouterError, match="not allowed"):
        invoker.invoke(profile_id="../calendar", task="x")


def test_runtime_config_contains_only_minimal_profiles_and_routes() -> None:
    settings = RuntimeSettings(
        discord_guild_id="guild-1",
        calendar_channel_id="calendar-1",
        api_key="api-key",
        model="gpt-4o-mini",
    )

    gateway = render_gateway_config(settings)
    profiles = render_profile_configs(settings)

    assert gateway["gateway"]["multiplex_profiles"] is True
    assert gateway["plugins"]["enabled"] == [
        "secretary_time",
        "secretary_calendar",
        "secretary_invoke",
    ]
    assert gateway["profile_routes"][0]["profile"] == "calendar"
    assert set(profiles) == {"general", "calendar"}
    assert "secretary_calendar" in profiles["calendar"]["toolsets"]
    assert "secretary_calendar" not in profiles["general"]["toolsets"]
    assert json.dumps(gateway, ensure_ascii=False).find("api-key") == -1


def test_preflight_rejects_placeholders_and_missing_calendar_credentials() -> None:
    with pytest.raises(PreflightError, match="DISCORD_BOT_TOKEN"):
        validate_environment(
            {
                "DISCORD_BOT_TOKEN": "",
                "DISCORD_GUILD_ID": "<guild>",
                "DISCORD_CALENDAR_CHANNEL_ID": "<channel>",
                "HERMES_API_KEY": "",
                "HERMES_MODEL": "gpt-4o-mini",
                "GOOGLE_CALENDAR_ID": "primary",
                "GOOGLE_SERVICE_ACCOUNT_JSON": "",
            }
        )


def test_preflight_accepts_service_account_deployment_environment() -> None:
    result = validate_environment(
        {
            "DISCORD_BOT_TOKEN": "discord-token",
            "DISCORD_GUILD_ID": "guild-1",
            "DISCORD_CALENDAR_CHANNEL_ID": "calendar-1",
            "HERMES_API_KEY": "hermes-key",
            "HERMES_MODEL": "gpt-4o-mini",
            "GOOGLE_CALENDAR_ID": "primary",
            "GOOGLE_SERVICE_ACCOUNT_JSON": "{\"type\":\"service_account\"}",
        }
    )

    assert result["calendar_credentials"] == "inline_json"
