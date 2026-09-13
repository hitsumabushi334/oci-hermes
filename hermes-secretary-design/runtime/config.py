from __future__ import annotations

import argparse
import copy
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
ALLOWED_PROVIDERS = frozenset({"opencodex", "cursor"})
LEGACY_PROVIDER_MAP = {
    "openai-api": "opencodex",
    "openai-codex": "opencodex",
    "custom": "opencodex",
}


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    discord_guild_id: str
    general_channel_id: str
    calendar_channel_id: str
    api_key: str = ""
    model: str = ""
    timezone: str = "Asia/Tokyo"
    gateway_base_url: str = "http://127.0.0.1:8642"
    model_provider: str = ""
    openai_base_url: str = ""
    custom_providers_json: str = ""
    cursor_direct_host: str = "127.0.0.1"
    cursor_direct_port: int = 8764
    # None means derive from general+calendar channel IDs.
    free_response_channel_ids: tuple[str, ...] | None = None

    @classmethod
    def from_environment(cls) -> RuntimeSettings:
        """Read runtime settings without requiring legacy model environment values."""
        general_channel_id = os.environ["DISCORD_GENERAL_CHANNEL_ID"]
        calendar_channel_id = os.environ["DISCORD_CALENDAR_CHANNEL_ID"]
        return cls(
            discord_guild_id=os.environ["DISCORD_GUILD_ID"],
            general_channel_id=general_channel_id,
            calendar_channel_id=calendar_channel_id,
            api_key=os.getenv("HERMES_API_KEY", ""),
            # These four values are retained solely for an explicit legacy override.
            model=os.getenv("HERMES_MODEL", ""),
            timezone=os.getenv("HERMES_TIMEZONE", "Asia/Tokyo"),
            gateway_base_url=os.getenv("HERMES_GATEWAY_BASE_URL", "http://127.0.0.1:8642"),
            model_provider=os.getenv("HERMES_MODEL_PROVIDER", ""),
            openai_base_url=os.getenv("OPENAI_BASE_URL", ""),
            custom_providers_json=os.getenv("HERMES_CUSTOM_PROVIDERS_JSON", ""),
            cursor_direct_host=os.getenv("HERMES_CURSOR_DIRECT_HOST", "127.0.0.1"),
            cursor_direct_port=int(os.getenv("HERMES_CURSOR_DIRECT_PORT", "8764")),
            free_response_channel_ids=_parse_free_response_channels(
                os.getenv("DISCORD_FREE_RESPONSE_CHANNELS")
            ),
        )



def _parse_free_response_channels(raw: str | None) -> tuple[str, ...] | None:
    """Parse Hermes DISCORD_FREE_RESPONSE_CHANNELS (comma-separated IDs).

    Unset/blank means the generator should derive general+calendar defaults.
    A non-empty value is an explicit override written into config.yaml.
    """
    if raw is None:
        return None
    parts = tuple(part.strip() for part in str(raw).split(",") if part.strip())
    return parts or None


def _free_response_channels(settings: RuntimeSettings) -> list[str]:
    if settings.free_response_channel_ids is not None:
        return list(settings.free_response_channel_ids)
    return [settings.general_channel_id, settings.calendar_channel_id]


def _config_path(filename: str, config_dir: str | Path | None = None) -> Path:
    directory = Path(config_dir) if config_dir is not None else CONFIG_DIR
    return directory / filename


def _load_yaml_document(filename: str, config_dir: str | Path | None = None) -> dict[str, Any]:
    path = _config_path(filename, config_dir)
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"unable to load {path}") from exc
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return loaded


def load_profiles_doc(config_dir: str | Path | None = None) -> dict[str, Any]:
    """Load policy profiles first, falling back to the bootstrap config registry."""
    if config_dir is None:
        policy_dir = CONFIG_DIR.parent / "policy"
        if (policy_dir / "profiles.yml").is_file():
            return _load_yaml_document("profiles.yml", policy_dir)
    return _load_yaml_document("profiles.yml", config_dir)


def load_models_doc(config_dir: str | Path | None = None) -> dict[str, Any]:
    """Load the provider and model-alias registry from the package config directory."""
    return _load_yaml_document("models.yml", config_dir)


def load_toolsets_doc(config_dir: str | Path | None = None) -> dict[str, Any]:
    """Load the toolset catalog and profile toolset policies."""
    return _load_yaml_document("toolsets.yml", config_dir)


def _mapping(value: object, context: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{context} must be a mapping")
    return value


def _deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(dict(base))
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, Mapping) and isinstance(value, Mapping):
            merged[key] = _deep_merge(current, value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def effective_model_policy(
    profile_id: str,
    models_doc: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return defaults deeply merged with the selected profile override."""
    document = load_models_doc() if models_doc is None else models_doc
    defaults = _mapping(
        document.get("profile_model_defaults"),
        "models.yml profile_model_defaults",
    )
    overrides_value = document.get("profile_model_overrides", {})
    overrides = _mapping(overrides_value, "models.yml profile_model_overrides")
    override_value = overrides.get(profile_id, {})
    override = _mapping(
        override_value,
        f"models.yml profile_model_overrides.{profile_id}",
    )
    return _deep_merge(defaults, override)


def normalize_model_provider(raw: str, *, allow_legacy: bool = False) -> str:
    """Normalize a registered provider, optionally for an explicit legacy override."""
    normalized = str(raw).strip().lower()
    if not normalized:
        raise ValueError("model provider must not be empty")
    if normalized in ALLOWED_PROVIDERS:
        return normalized
    if allow_legacy and normalized in LEGACY_PROVIDER_MAP:
        return LEGACY_PROVIDER_MAP[normalized]
    raise ValueError(f"unknown model provider: {raw!r}")


def resolve_model_block(
    profile_id: str,
    models_doc: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve a profile alias through its provider registry entry."""
    document = load_models_doc() if models_doc is None else models_doc
    policy = effective_model_policy(profile_id, document)
    alias = str(policy.get("default_alias", "")).strip()
    if not alias:
        raise ValueError(f"profile {profile_id!r} has no default_alias")

    aliases = _mapping(document.get("model_aliases"), "models.yml model_aliases")
    alias_entry = _mapping(aliases.get(alias), f"models.yml model_aliases.{alias}")
    upstream_model = str(alias_entry.get("upstream_model", "")).strip()
    if not upstream_model:
        raise ValueError(f"models.yml model_aliases.{alias} has no upstream_model")
    provider_id = normalize_model_provider(str(alias_entry.get("provider_id", "")))

    providers = _mapping(document.get("providers"), "models.yml providers")
    provider_entry = _mapping(
        providers.get(provider_id),
        f"models.yml providers.{provider_id}",
    )
    if provider_entry.get("enabled") is False:
        raise ValueError(f"models.yml providers.{provider_id} is disabled")
    base_url = str(provider_entry.get("base_url", "")).strip()
    if not base_url:
        raise ValueError(f"models.yml providers.{provider_id} has no base_url")
    api_mode = str(provider_entry.get("api_mode", "")).strip()
    if not api_mode:
        raise ValueError(f"models.yml providers.{provider_id} has no api_mode")

    return {
        "default": upstream_model,
        "provider": provider_id,
        "base_url": base_url,
        "api_mode": api_mode,
    }


def list_profile_ids(profiles_doc: Mapping[str, Any] | None = None) -> list[str]:
    """Return every profile id declared by profiles.yml in registry order."""
    document = load_profiles_doc() if profiles_doc is None else profiles_doc
    profiles = _mapping(document.get("profiles"), "profiles.yml profiles")
    profile_ids: list[str] = []
    for profile_id in profiles:
        normalized = str(profile_id).strip()
        if not normalized:
            raise ValueError("profiles.yml contains an empty profile id")
        profile_ids.append(normalized)
    return profile_ids


def apply_legacy_model_override(
    model_block: Mapping[str, Any],
    settings: RuntimeSettings,
) -> dict[str, Any]:
    """Apply explicitly supplied legacy model env fields after registry resolution.

    Normal generation leaves HERMES_MODEL*, OPENAI_BASE_URL, and
    HERMES_CUSTOM_PROVIDERS_JSON unused.  RuntimeSettings retains their values so
    callers that deliberately opt into the legacy path can override the registry.
    """
    overridden = dict(model_block)
    model = str(settings.model).strip()
    provider = str(settings.model_provider).strip()
    base_url = str(settings.openai_base_url).strip()
    if model:
        overridden["default"] = model
    if provider:
        provider_id = normalize_model_provider(provider, allow_legacy=True)
        overridden["provider"] = provider_id
        # Re-resolve connection fields from the selected provider registry entry so a
        # legacy provider switch cannot leave behind the previous provider's api_mode.
        providers = _mapping(load_models_doc().get("providers"), "models.yml providers")
        provider_entry = _mapping(
            providers.get(provider_id),
            f"models.yml providers.{provider_id}",
        )
        registry_base_url = str(provider_entry.get("base_url", "")).strip()
        registry_api_mode = str(provider_entry.get("api_mode", "")).strip()
        if registry_base_url and not base_url:
            overridden["base_url"] = registry_base_url
        if registry_api_mode:
            overridden["api_mode"] = registry_api_mode
    if base_url:
        overridden["base_url"] = base_url
    return overridden


def _legacy_override_requested(settings: RuntimeSettings) -> bool:
    return bool(
        str(settings.model).strip()
        or str(settings.model_provider).strip()
        or str(settings.openai_base_url).strip()
    )


def _model_block(settings: RuntimeSettings, profile_id: str = "general") -> dict[str, Any]:
    return apply_legacy_model_override(resolve_model_block(profile_id), settings)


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
        "model": _model_block(settings, "general"),
        "toolsets": ["hermes-cli", "secretary_time", "secretary_bridge"],
        "plugins": {
            "enabled": ["secretary_time", "secretary_calendar", "secretary_bridge"],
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
            "free_response_channels": _free_response_channels(settings),
            "auto_thread": True,
            "history_backfill": True,
        },
        "agent": {
            "bot_mode_protocol": True,
            "gateway_timeout": 900,
            "disabled_toolsets": [
                "terminal",
                "file",
                "browser",
                "discord_admin",
                "moa",
            ],
        },
        "kanban": {
            "dispatch_in_gateway": True,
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
    # Custom providers are intentionally legacy-only and are never emitted by
    # the normal registry path.  A model/base-url/provider override explicitly
    # opts into the legacy path.
    if _legacy_override_requested(settings) and str(settings.custom_providers_json).strip():
        config["custom_providers"] = parse_custom_providers(settings.custom_providers_json)
    return config


def _render_toolset_name(
    toolset_id: str,
    catalog: Mapping[str, Any],
) -> str:
    if toolset_id == "secretary_bridge":
        return "secretary_bridge"
    if toolset_id == "secretary_current_datetime":
        return "secretary_time"
    catalog_entry = catalog.get(toolset_id)
    if isinstance(catalog_entry, Mapping):
        plugin = str(catalog_entry.get("plugin", "")).strip()
        if plugin == "secretary_time":
            return "secretary_time"
        if plugin == "secretary_bridge":
            return "secretary_bridge"
    return toolset_id


def _profile_toolsets(
    profile_id: str,
    toolsets_doc: Mapping[str, Any],
) -> tuple[list[str], list[str]]:
    catalog = _mapping(toolsets_doc.get("toolset_catalog", {}), "toolsets.yml toolset_catalog")
    policies = _mapping(toolsets_doc.get("profile_toolsets"), "toolsets.yml profile_toolsets")
    policy = policies.get(profile_id)
    if not isinstance(policy, Mapping):
        if profile_id == "worker":
            return ["hermes-cli", "kanban"], []
        raise ValueError(f"toolsets.yml profile_toolsets.{profile_id} must be a mapping")
    allow = policy.get("allow", [])
    disabled = policy.get("disabled_tools", [])
    if not isinstance(allow, list):
        raise ValueError(f"toolsets.yml profile_toolsets.{profile_id}.allow must be a list")
    if not isinstance(disabled, list):
        raise ValueError(
            f"toolsets.yml profile_toolsets.{profile_id}.disabled_tools must be a list"
        )

    rendered = ["hermes-cli"]
    for value in allow:
        toolset_id = str(value).strip()
        if not toolset_id:
            raise ValueError(f"toolsets.yml profile_toolsets.{profile_id}.allow has an empty id")
        toolset_name = _render_toolset_name(toolset_id, catalog)
        if toolset_name not in rendered:
            rendered.append(toolset_name)
    return rendered, [str(value) for value in disabled]


def render_profile_configs(settings: RuntimeSettings) -> dict[str, dict[str, Any]]:
    """Render one Hermes config for every profile declared by profiles.yml."""
    profiles_doc = load_profiles_doc()
    models_doc = load_models_doc()
    toolsets_doc = load_toolsets_doc()
    rendered: dict[str, dict[str, Any]] = {}
    for profile_id in list_profile_ids(profiles_doc):
        toolsets, disabled = _profile_toolsets(profile_id, toolsets_doc)
        profile_config: dict[str, Any] = {
            "model": apply_legacy_model_override(
                resolve_model_block(profile_id, models_doc),
                settings,
            ),
            "toolsets": toolsets,
            "agent": {"disabled_toolsets": disabled},
        }
        if profile_id == "general":
            profile_config["terminal"] = {
                "backend": "docker",
                "docker_image": "nikolaik/python-nodejs:python3.11-nodejs20",
                "docker_mount_cwd_to_workspace": False,
                "docker_run_as_host_user": False,
                "docker_network": False,
                "container_persistent": False,
            }
            profile_config["code_execution"] = {"mode": "strict"}
        rendered[profile_id] = profile_config
    return rendered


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
