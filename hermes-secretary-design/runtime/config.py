from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    discord_guild_id: str
    general_channel_id: str
    calendar_channel_id: str
    api_key: str = ""
    model: str = ""
    timezone: str = "Asia/Tokyo"
    gateway_base_url: str = "http://127.0.0.1:8642"

    @classmethod
    def from_environment(cls) -> RuntimeSettings:
        return cls(
            discord_guild_id=os.environ["DISCORD_GUILD_ID"],
            general_channel_id=os.environ["DISCORD_GENERAL_CHANNEL_ID"],
            calendar_channel_id=os.environ["DISCORD_CALENDAR_CHANNEL_ID"],
            api_key=os.getenv("HERMES_API_KEY", ""),
            model=os.getenv("HERMES_MODEL", ""),
            timezone=os.getenv("HERMES_TIMEZONE", "Asia/Tokyo"),
            gateway_base_url=os.getenv("HERMES_GATEWAY_BASE_URL", "http://127.0.0.1:8642"),
        )


def render_gateway_config(settings: RuntimeSettings) -> dict[str, Any]:
    """Render non-secret Hermes settings for one default multiplex gateway."""
    return {
        "model": settings.model,
        "toolsets": ["hermes-cli", "secretary_time", "secretary_invoke"],
        "plugins": {
            "enabled": ["secretary_time", "secretary_calendar", "secretary_invoke"],
        },
        "platforms": {
            "api_server": {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 8642,
            },
        },
        "gateway": {
            "multiplex_profiles": True,
            "profile_routes": [
                {
                    "name": "general-channel",
                    "platform": "discord",
                    "guild_id": settings.discord_guild_id,
                    "chat_id": settings.general_channel_id,
                    "profile": "general",
                    "enabled": True,
                },
                {
                    "name": "calendar-channel",
                    "platform": "discord",
                    "guild_id": settings.discord_guild_id,
                    "chat_id": settings.calendar_channel_id,
                    "profile": "calendar",
                    "enabled": True,
                },
            ],
        },
        "profile_routes": [
            {
                "name": "general-channel",
                "platform": "discord",
                "guild_id": settings.discord_guild_id,
                "chat_id": settings.general_channel_id,
                "profile": "general",
                "enabled": True,
            },
            {
                "name": "calendar-channel",
                "platform": "discord",
                "guild_id": settings.discord_guild_id,
                "chat_id": settings.calendar_channel_id,
                "profile": "calendar",
                "enabled": True,
            },
        ],
        "discord": {
            "require_mention": True,
            "allowed_channels": [
                settings.general_channel_id,
                settings.calendar_channel_id,
            ],
            "auto_thread": True,
            "history_backfill": True,
        },
        "agent": {
            "gateway_timeout": 900,
            "disabled_toolsets": [
                "terminal",
                "file",
                "browser",
                "web",
                "discord_admin",
                "code_execution",
                "moa",
            ],
        },
        "timezone": settings.timezone,
    }


def render_profile_configs(settings: RuntimeSettings) -> dict[str, dict[str, Any]]:
    common_disabled = [
        "terminal",
        "file",
        "browser",
        "web",
        "discord_admin",
        "code_execution",
        "moa",
    ]
    return {
        "general": {
            "model": settings.model,
            "toolsets": ["hermes-cli", "secretary_time", "secretary_invoke"],
            "agent": {"disabled_toolsets": common_disabled + ["secretary_calendar"]},
        },
        "calendar": {
            "model": settings.model,
            "toolsets": ["hermes-cli", "secretary_time", "secretary_calendar"],
            "agent": {"disabled_toolsets": common_disabled + ["secretary_invoke"]},
        },
    }


def write_configs(output_root: str | Path, settings: RuntimeSettings) -> None:
    root = Path(output_root)
    root.mkdir(parents=True, exist_ok=True)
    (root / "config.yaml").write_text(
        yaml.safe_dump(render_gateway_config(settings), allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    for profile_id, config in render_profile_configs(settings).items():
        profile_dir = root / "profiles" / profile_id
        profile_dir.mkdir(parents=True, exist_ok=True)
        (profile_dir / "config.yaml").write_text(
            yaml.safe_dump(config, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Render minimal Hermes Secretary config")
    parser.add_argument("--output", required=True, help="HERMES_HOME to render")
    args = parser.parse_args()
    write_configs(args.output, RuntimeSettings.from_environment())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
