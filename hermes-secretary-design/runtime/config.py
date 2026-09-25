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
DISCORD_ROUTES_PATH = CONFIG_DIR / "discord-routes.yml"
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
    mail_channel_id: str = ""
    discussion_channel_id: str = ""
    worker_channel_id: str = ""
    bot_admin_channel_id: str = ""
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
            mail_channel_id=os.getenv("DISCORD_MAIL_CHANNEL_ID", ""),
            discussion_channel_id=os.getenv("DISCORD_DISCUSSION_CHANNEL_ID", ""),
            worker_channel_id=os.getenv("DISCORD_WORKER_CHANNEL_ID", ""),
            bot_admin_channel_id=os.getenv("DISCORD_BOT_ADMIN_CHANNEL_ID", ""),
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


def _configured_channel_id(value: str) -> str | None:
    """Return a channel ID if it is set and not a placeholder."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or value.startswith("<") and value.endswith(">"):
        return None
    return value


def _discord_profile_routes(settings: RuntimeSettings) -> list[dict[str, Any]]:
    """Build Discord channel-to-profile routes from configured IDs."""
    routes = [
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
    ]
    optional = [
        ("mail-channel", settings.mail_channel_id, "mail"),
        ("discussion-channel", settings.discussion_channel_id, "discussion"),
        ("worker-channel", settings.worker_channel_id, "worker"),
        ("bot-admin-channel", settings.bot_admin_channel_id, "bot_admin"),
    ]
    for name, chat_id, profile in optional:
        cid = _configured_channel_id(chat_id)
        if cid is not None:
            routes.append(
                {
                    "name": name,
                    "platform": "discord",
                    "guild_id": settings.discord_guild_id,
                    "chat_id": cid,
                    "profile": profile,
                    "enabled": True,
                }
            )
    return _merge_registry_routes(routes, settings)


def _merge_registry_routes(
    routes: list[dict[str, Any]], settings: RuntimeSettings
) -> list[dict[str, Any]]:
    """Overlay Bot Admin managed routes (config/discord-routes.yml) by name."""
    path = Path(DISCORD_ROUTES_PATH)
    if not path.is_file():
        return routes
    document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    merged = {route["name"]: route for route in routes}
    for entry in document.get("routes") or []:
        name = str(entry.get("name", ""))
        chat_id = _configured_channel_id(str(entry.get("chat_id", "")))
        if not name:
            continue
        # A pending "${created:...}" id or a disabled entry removes the route.
        if entry.get("enabled", True) is False or chat_id is None or not chat_id.isdigit():
            merged.pop(name, None)
            continue
        merged[name] = {
            "name": name,
            "platform": "discord",
            "guild_id": settings.discord_guild_id,
            "chat_id": chat_id,
            "profile": str(entry["profile"]),
            "enabled": True,
        }
    return list(merged.values())


def _free_response_channels(settings: RuntimeSettings) -> list[str]:
    if settings.free_response_channel_ids is not None:
        return list(settings.free_response_channel_ids)
    return [
        cid
        for cid in [
            settings.general_channel_id,
            settings.calendar_channel_id,
            settings.mail_channel_id,
            settings.discussion_channel_id,
            settings.worker_channel_id,
            settings.bot_admin_channel_id,
        ]
        if _configured_channel_id(cid) is not None
    ]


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


_CORE_PLUGIN_NAMES = ("secretary_time", "secretary_calendar", "secretary_bridge")


def _enabled_plugin_names(
    toolsets_doc: Mapping[str, Any] | None = None,
) -> list[str]:
    """Return only catalog-declared plugins plus the core runtime bundle."""
    document = toolsets_doc if toolsets_doc is not None else load_toolsets_doc()
    catalog = _mapping(document.get("toolset_catalog", {}), "toolsets.yml toolset_catalog")
    enabled = list(_CORE_PLUGIN_NAMES)
    seen = set(enabled)
    for entry in catalog.values():
        if not isinstance(entry, Mapping):
            continue
        if entry.get("kind") != "hermes_plugin":
            continue
        raw_plugin_name = entry.get("plugin")
        if not isinstance(raw_plugin_name, str):
            continue
        plugin_name = raw_plugin_name.strip()
        if plugin_name and plugin_name not in seen:
            enabled.append(plugin_name)
            seen.add(plugin_name)
    return enabled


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


def _resolve_alias_block(alias: str, document: Mapping[str, Any]) -> dict[str, Any]:
    """Resolve one model alias through its provider registry entry."""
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
    return _resolve_alias_block(alias, document)


def resolve_service_model_block(
    service_id: str,
    models_doc: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve a non-profile service model (``service_models``) alias."""
    document = load_models_doc() if models_doc is None else models_doc
    services = _mapping(document.get("service_models", {}), "models.yml service_models")
    service = _mapping(services.get(service_id), f"models.yml service_models.{service_id}")
    alias = str(service.get("default_alias", "")).strip()
    if not alias:
        raise ValueError(f"service {service_id!r} has no default_alias")
    return _resolve_alias_block(alias, document)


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
    enabled_plugins = _enabled_plugin_names()
    profile_routes = _discord_profile_routes(settings)
    config: dict[str, Any] = {
        "model": _model_block(settings, "general"),
        "toolsets": ["hermes-cli", *enabled_plugins],
        "plugins": {
            "enabled": enabled_plugins,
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
            "profile_routes": list(profile_routes),
        },
        "profile_routes": list(profile_routes),
        "discord": {
            "require_mention": True,
            "allowed_channels": [route["chat_id"] for route in profile_routes],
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
        if str(catalog_entry.get("kind", "")).strip() == "hermes_connector":
            return None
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
        if toolset_name and toolset_name not in rendered:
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
