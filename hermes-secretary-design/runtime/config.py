from __future__ import annotations

import argparse
import json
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
    model_provider: str = "cursor"
    openai_base_url: str = ""
    custom_providers_json: str = ""
    cursor_direct_host: str = "127.0.0.1"
    cursor_direct_port: int = 8764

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
            model_provider=normalize_model_provider(os.getenv("HERMES_MODEL_PROVIDER", "")),
            openai_base_url=os.getenv("OPENAI_BASE_URL", ""),
            custom_providers_json=os.getenv("HERMES_CUSTOM_PROVIDERS_JSON", ""),
            cursor_direct_host=os.getenv("HERMES_CURSOR_DIRECT_HOST", "127.0.0.1"),
            cursor_direct_port=int(os.getenv("HERMES_CURSOR_DIRECT_PORT", "8764")),
        )


def normalize_model_provider(raw: str) -> str:
    normalized = str(raw).strip().lower()
    if not normalized or normalized == "cursor":
        return "cursor"
    return "opencodex"


def _model_block(settings: RuntimeSettings) -> dict[str, Any]:
    provider = normalize_model_provider(settings.model_provider)
    model_config: dict[str, Any] = {
        "default": settings.model,
        "provider": provider,
    }
    if provider == "opencodex" and settings.openai_base_url:
        model_config["base_url"] = settings.openai_base_url
    return model_config


def parse_custom_providers(raw: str) -> list[dict[str, Any]]:
    if not str(raw).strip():
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("HERMES_CUSTOM_PROVIDERS_JSON is not valid JSON") from exc
    if not isinstance(parsed, list):
        raise ValueError("HERMES_CUSTOM_PROVIDERS_JSON must be a JSON array")
    providers: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            raise ValueError("each custom provider must be an object")
        name = str(item.get("name", "")).strip()
        base_url = str(item.get("base_url", "")).strip()
        if not name or not base_url:
            raise ValueError("each custom provider requires name and base_url")
        provider: dict[str, Any] = {"name": name, "base_url": base_url}
        key_env = str(item.get("key_env", "")).strip()
        if key_env:
            provider["key_env"] = key_env
        api_mode = str(item.get("api_mode", "chat_completions")).strip() or "chat_completions"
        provider["api_mode"] = api_mode
        providers.append(provider)
    return providers


def render_gateway_config(settings: RuntimeSettings) -> dict[str, Any]:
    """Render non-secret Hermes settings for one default multiplex gateway."""
    config: dict[str, Any] = {
        "model": _model_block(settings),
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
                "discord_admin",
                "moa",
            ],
        },
        "terminal": {
            "backend": "docker",
            "docker_image": "nikolaik/python-nodejs:python3.11-nodejs20",
            "docker_mount_cwd_to_workspace": False,
            "docker_run_as_host_user": False,
            "docker_network": False,
            "container_persistent": False,
        },
        "code_execution": {
            "mode": "strict",
        },
        "timezone": settings.timezone,
    }
    custom_providers = parse_custom_providers(settings.custom_providers_json)
    if custom_providers:
        config["custom_providers"] = custom_providers
    return config


def render_profile_configs(settings: RuntimeSettings) -> dict[str, dict[str, Any]]:
    common_disabled = [
        "terminal",
        "file",
        "browser",
        "discord_admin",
        "moa",
    ]
    calendar_disabled = [
        "terminal",
        "file",
        "browser",
        "web",
        "discord_admin",
        "code_execution",
        "moa",
    ]
    model_block = _model_block(settings)
    return {
        "general": {
            "model": model_block,
            "toolsets": ["hermes-cli", "secretary_time", "secretary_invoke"],
            "agent": {"disabled_toolsets": common_disabled + ["secretary_calendar"]},
            "terminal": {
                "backend": "docker",
                "docker_image": "nikolaik/python-nodejs:python3.11-nodejs20",
                "docker_mount_cwd_to_workspace": False,
                "docker_run_as_host_user": False,
                "docker_network": False,
                "container_persistent": False,
            },
            "code_execution": {
                "mode": "strict",
            },
        },
        "calendar": {
            "model": model_block,
            "toolsets": ["hermes-cli", "secretary_time", "secretary_calendar"],
            "agent": {"disabled_toolsets": calendar_disabled + ["secretary_invoke"]},
        },
        "researcher": {
            "model": model_block,
            "toolsets": ["hermes-cli", "secretary_time"],
            "agent": {
                "disabled_toolsets": [
                    "terminal",
                    "file",
                    "discord_admin",
                    "code_execution",
                    "moa",
                    "secretary_calendar",
                    "secretary_invoke",
                ]
            },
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
