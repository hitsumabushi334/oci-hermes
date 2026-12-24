from __future__ import annotations

import argparse
import copy
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from runtime.escalation import TOOLSET as ESCALATION_TOOLSET
from runtime.profile_env import set_profile_env
from runtime.wiki_owner import owner_identities

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
DISCORD_ROUTES_PATH = CONFIG_DIR / "discord-routes.yml"
OPENCODE_GO_PROVIDER = "opencode-go"
OPENCODE_GO_KEY_ENV = "OPENCODE_GO_API_KEY"
ALLOWED_PROVIDERS = frozenset(
    {"opencodex", "cursor", "claude-subscription-directsdk-experimental", OPENCODE_GO_PROVIDER}
)
LEGACY_PROVIDER_MAP = {
    "openai-api": "opencodex",
    "openai-codex": "opencodex",
    "custom": "opencodex",
}
_PERSONA_START = "<!-- shared persona: start -->\n"
_PERSONA_END = "\n<!-- shared persona: end -->\n\n"
# Historical stock General SOUL bodies, after universal-newline decoding.
_PRIOR_GENERAL_SOUL_DIGESTS = frozenset({
    "e45079c07a8a5b145052d1f527eabd94f61441417669c60d6adbeeb9b640e719",
    "f81b6f319da6d0396261d06b8c29097e514dc39c256ea429b0fe8867af4df2fc",
    "cb25867a81866d4f05b40b45de4f84ad9869c7ff40caa35bccdf4d3ace3714f8",
    "f7c1909143d7f97e8af85316a15dd7894d72cba445222e703af86d8388831944",
})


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
    model_provider: str = ""
    openai_base_url: str = ""
    custom_providers_json: str = ""
    # None means use the default mention-free channels.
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
            model_provider=os.getenv("HERMES_MODEL_PROVIDER", ""),
            openai_base_url=os.getenv("OPENAI_BASE_URL", ""),
            custom_providers_json=os.getenv("HERMES_CUSTOM_PROVIDERS_JSON", ""),
            free_response_channel_ids=_parse_free_response_channels(
                os.getenv("DISCORD_FREE_RESPONSE_CHANNELS")
            ),
        )



def _parse_free_response_channels(raw: str | None) -> tuple[str, ...] | None:
    """Parse Hermes DISCORD_FREE_RESPONSE_CHANNELS (comma-separated IDs).

    Unset/blank means the generator should use the default mention-free channels.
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


def _free_response_channels(settings: RuntimeSettings, profile_routes: list[dict[str, Any]]) -> list[str]:
    if settings.free_response_channel_ids is not None:
        return list(settings.free_response_channel_ids)
    direct_channels = [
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
    research_channels = (route["chat_id"] for route in profile_routes if route["profile"] == "researcher")
    return list(dict.fromkeys([*direct_channels, *research_channels]))


_DEMO_EXTERNAL_TOOLS = [
    "web", "browser", "secretary_bridge", "secretary_research_browser", "secretary_social_search",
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


def load_approvals_doc(config_dir: str | Path | None = None) -> dict[str, Any]:
    """Load the Smart approvals policy (config/approvals.yml)."""
    return _load_yaml_document("approvals.yml", config_dir)


def load_memory_doc(config_dir: str | Path | None = None) -> dict[str, Any]:
    """Load the external memory policy (config/memory.yml)."""
    return _load_yaml_document("memory.yml", config_dir)


def load_bot_desktop_doc(config_dir: str | Path | None = None) -> dict[str, Any]:
    """Load the Bot Desktop enablement (config/bot_desktop.yml)."""
    return _load_yaml_document("bot_desktop.yml", config_dir)


_CORE_PLUGIN_NAMES = ("secretary_time", "secretary_calendar", "secretary_bridge")
# Hook-only plugin (approval audit + memory secret guard); enabled for every
# profile but never rendered as a toolset because it registers no tools.
GOVERNANCE_PLUGIN = "secretary_governance"
# Discord /secret modal plus a pre_gateway_dispatch guard. Each profile bot runs
# its own home's plugins, so every home enables it.
SECRETS_PLUGIN = "secretary_secrets"
RESEARCH_WEB_SEARCH_PLUGIN = "secretary_web_search"
_APPROVAL_MODE_STRICTNESS = {"off": 0, "smart": 1, "manual": 2}
_CLASSIFICATION_RANK = {"PUBLIC": 0, "INTERNAL": 1, "CONFIDENTIAL": 2, "RESTRICTED": 3}


def _enabled_plugin_names(
    toolsets_doc: Mapping[str, Any] | None = None,
    *, profile_id: str | None = None,
) -> list[str]:
    """Return only catalog-declared plugins plus the core runtime bundle."""
    document = toolsets_doc if toolsets_doc is not None else load_toolsets_doc()
    catalog = _mapping(document.get("toolset_catalog", {}), "toolsets.yml toolset_catalog")
    enabled = list(_CORE_PLUGIN_NAMES)
    seen = set(enabled)
    for entry in catalog.values():
        if not isinstance(entry, Mapping):
            continue
        only_profiles = entry.get("only_profiles")
        if only_profiles is not None and (
            not isinstance(only_profiles, list) or profile_id not in only_profiles
        ):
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


def _approvals_section(profile_id: str | None, approvals_doc: Mapping[str, Any]) -> dict[str, Any]:
    """Return Hermes ``approvals``; a profile override may only tighten ``mode``."""
    base = dict(_mapping(approvals_doc.get("approvals"), "approvals.yml approvals"))
    base_mode = str(base.get("mode", "")).strip()
    if base_mode not in _APPROVAL_MODE_STRICTNESS:
        raise ValueError(f"approvals.yml approvals.mode is invalid: {base_mode!r}")
    overrides = _mapping(
        approvals_doc.get("profile_overrides") or {}, "approvals.yml profile_overrides"
    )
    override_value = overrides.get(profile_id) if profile_id is not None else None
    if override_value is not None:
        context = f"approvals.yml profile_overrides.{profile_id}"
        override = _mapping(override_value, context)
        if set(override) - {"mode"}:
            raise ValueError(f"{context} may only set mode")
        mode = str(override.get("mode", base_mode)).strip()
        strictness = _APPROVAL_MODE_STRICTNESS.get(mode, -1)
        if strictness < _APPROVAL_MODE_STRICTNESS[base_mode]:
            raise ValueError(f"{context}.mode must be stricter than or equal to {base_mode!r}")
        base["mode"] = mode
    return copy.deepcopy(base)


def _approval_reviewer_block(
    approvals_doc: Mapping[str, Any], models_doc: Mapping[str, Any]
) -> dict[str, Any]:
    """Resolve ``auxiliary.approval`` from the model registry (never an api_key)."""
    service = str(approvals_doc.get("reviewer_service", "")).strip()
    if not service:
        raise ValueError("approvals.yml reviewer_service is required")
    block = resolve_service_model_block(service, models_doc)
    return {
        "provider": block["provider"],
        "model": block["default"],
        "base_url": block["base_url"],
        "api_mode": block["api_mode"],
        "timeout": int(approvals_doc.get("reviewer_timeout", 30)),
    }


def _governance_sections(
    profile_id: str | None,
    approvals_doc: Mapping[str, Any],
    models_doc: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "approvals": _approvals_section(profile_id, approvals_doc),
        # Permanent "always" approvals are never pre-seeded.
        "command_allowlist": [],
        "auxiliary": {"approval": _approval_reviewer_block(approvals_doc, models_doc)},
        "security": {"redact_secrets": True},
        # Keep authorized tool schemas eager so Discord progress shows the
        # actual tool calls instead of Tool Search schema lookups.
        "tools": {"tool_search": {"enabled": "off"}},
    }


def _discord_display_sections() -> dict[str, Any]:
    return {
        "streaming": {"enabled": True, "transport": "edit"},
        "display": {"platforms": {"discord": {"tool_progress": "all"}}},
    }


_DISABLED_PLUGINS = ("weixin", "hermes-mobile-app-connector")


def _supermemory_install_opted_in() -> bool:
    """Match install.sh: supermemory is enabled only when explicitly opted in."""
    return str(os.environ.get("SECRETARY_INSTALL_SUPERMEMORY", "0")).strip() == "1"


def supermemory_profile_settings(
    profile_id: str,
    memory_doc: Mapping[str, Any],
    profiles_doc: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Return ``supermemory.json`` for a profile, or ``None`` when memory is excluded."""
    provider = str(memory_doc.get("provider", "")).strip()
    if provider != "supermemory":
        return None
    # Default install skips the external plugin; keep renderer/config in sync.
    if not _supermemory_install_opted_in():
        return None
    if profile_id in set(memory_doc.get("excluded_profiles") or []):
        return None
    settings = dict(_mapping(memory_doc.get("defaults") or {}, "memory.yml defaults"))
    limit = str(memory_doc.get("auto_capture_max_classification", "PUBLIC")).strip().upper()
    if limit not in _CLASSIFICATION_RANK:
        raise ValueError("memory.yml auto_capture_max_classification is invalid")
    # Provider capture sends whole turns without the explicit-save secret guard.
    # Keep it disabled for every profile until a guarded capture path exists.
    settings["auto_capture"] = False
    shared = memory_doc.get("shared_container")
    if isinstance(shared, Mapping) and str(shared.get("tag", "")).strip():
        settings["enable_custom_container_tags"] = True
        settings["custom_containers"] = [str(shared["tag"]).strip()]
        settings["custom_container_instructions"] = " ".join(
            str(shared.get("instructions", "")).split()
        )
    return settings


def _profile_memory(profile_id, memory_doc, profiles_doc):
    if profile_id in set(memory_doc.get("excluded_profiles") or []):
        return None
    url = os.environ.get("SHARED_WIKI_URL", "").strip()
    if not url:
        return supermemory_profile_settings(profile_id, memory_doc, profiles_doc)
    if _supermemory_install_opted_in():
        raise ValueError("SHARED_WIKI_URL and SECRETARY_INSTALL_SUPERMEMORY=1 are mutually exclusive")
    wiki = _mapping(memory_doc.get("shared_wiki"), "memory.yml shared_wiki")
    if profile_id not in (wiki.get("profiles") or []):
        return None
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError("SHARED_WIKI_URL must be an HTTPS origin")
    if not os.environ.get("SHARED_WIKI_TOKEN", "").strip():
        raise ValueError("shared Wiki requires SHARED_WIKI_TOKEN")
    return {"url": url, "owner_identities": owner_identities(wiki.get("owner_identities"))}


def _memory_plugin_name(memory_doc: Mapping[str, Any]) -> str:
    plugin = memory_doc.get("plugin")
    name = plugin.get("name") if isinstance(plugin, Mapping) else None
    return str(name or memory_doc.get("provider", "")).strip()


def _with_extra_plugins(
    base: list[str], memory_settings: Mapping[str, Any] | None, memory_doc: Mapping[str, Any]
) -> list[str]:
    plugins = list(base)
    extras = [GOVERNANCE_PLUGIN, SECRETS_PLUGIN]
    if memory_settings is not None and "owner_identities" not in memory_settings:
        extras.append(_memory_plugin_name(memory_doc))
    for name in extras:
        if name and name not in plugins:
            plugins.append(name)
    return plugins


def _apply_memory(
    config: dict[str, Any],
    memory_settings: Mapping[str, Any] | None,
    memory_doc: Mapping[str, Any],
) -> None:
    if memory_settings is not None:
        config["memory"] = (
            {"provider": "shared-wiki", "user_profile_enabled": False}
            if "owner_identities" in memory_settings
            else {"provider": str(memory_doc["provider"]).strip()}
        )


def validate_bot_desktop_profiles(
    profile_ids: list[str] | tuple[str, ...], bot_desktop_doc: Mapping[str, Any]
) -> None:
    """Fail closed when bot_desktop.yml enables a profile that does not exist."""
    enabled = bot_desktop_doc.get("enabled_profiles") or []
    if not isinstance(enabled, list):
        raise TypeError("bot_desktop.yml enabled_profiles must be a list")
    unknown = sorted(str(item) for item in enabled if str(item) not in set(profile_ids))
    if unknown:
        raise ValueError(f"bot_desktop.yml enabled_profiles has unknown profiles: {unknown}")


def _media_delivery_gateway_settings() -> dict[str, Any]:
    artifact_root = os.getenv("ARTIFACT_ROOT", "").strip() or "/var/lib/hermes-secretary/artifacts"
    return {
        "strict": True,
        "media_delivery_allow_dirs": [artifact_root],
    }


def render_gateway_config(settings: RuntimeSettings) -> dict[str, Any]:
    """Render non-secret Hermes settings for one default multiplex gateway."""
    toolsets_doc = load_toolsets_doc()
    enabled_plugins = _enabled_plugin_names(toolsets_doc, profile_id="general")
    general_toolsets, _ = _profile_toolsets("general", toolsets_doc)
    gateway_toolsets = ["hermes-cli", *enabled_plugins]
    if "secretary_general_artifacts" in general_toolsets:
        gateway_toolsets.append("secretary_general_artifacts")
    profile_routes = _discord_profile_routes(settings)
    memory_doc = load_memory_doc()
    # The root home serves the general gateway, so it follows the general policy.
    profiles_doc = load_profiles_doc()
    root_memory = _profile_memory("general", memory_doc, profiles_doc)
    config: dict[str, Any] = {
        "model": _model_block(settings, "general"),
        "toolsets": gateway_toolsets,
        "plugins": {
            "enabled": _with_extra_plugins(enabled_plugins, root_memory, memory_doc),
            "disabled": list(_DISABLED_PLUGINS),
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
            **_media_delivery_gateway_settings(),
        },
        "profile_routes": list(profile_routes),
        "discord": {
            "require_mention": True,
            "allowed_channels": [route["chat_id"] for route in profile_routes],
            "free_response_channels": _free_response_channels(settings, profile_routes),
            "auto_thread": True,
            "free_response_auto_thread": True,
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
    if home_channel := _configured_channel_id(settings.general_channel_id):
        config["platforms"]["discord"] = {
            "home_channel": {"platform": "discord", "chat_id": home_channel, "name": "General"},
        }
    config.update(_discord_display_sections())
    config.update(_governance_sections(None, load_approvals_doc(), load_models_doc()))
    if os.getenv("HERMES_INTERVIEW_DEMO") == "1":
        disabled = config["agent"]["disabled_toolsets"]
        disabled.extend(tool for tool in _DEMO_EXTERNAL_TOOLS if tool not in disabled)
    _apply_memory(config, root_memory, memory_doc)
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
    demo = os.getenv("HERMES_INTERVIEW_DEMO") == "1"
    rendered = ["hermes-cli"]
    for value in allow:
        toolset_id = str(value).strip()
        if not toolset_id:
            raise ValueError(f"toolsets.yml profile_toolsets.{profile_id}.allow has an empty id")
        entry = catalog.get(toolset_id)
        only_profiles = entry.get("only_profiles") if isinstance(entry, Mapping) else None
        if only_profiles is not None and (
            not isinstance(only_profiles, list) or profile_id not in only_profiles
        ):
            raise ValueError(
                f"toolsets.yml profile_toolsets.{profile_id}.allow cannot include {toolset_id}: "
                "not permitted by only_profiles"
            )
        toolset_name = _render_toolset_name(toolset_id, catalog)
        if toolset_name and toolset_name not in rendered:
            rendered.append(toolset_name)
    if profile_id == "researcher" and demo:
        return [name for name in rendered if name in {"hermes-cli", "web", ESCALATION_TOOLSET}], [
            *disabled, "browser", "secretary_research_browser",
            "secretary_social_search", "secretary_attachment_read", "secretary_reference_read",
        ]
    if profile_id == "general" and demo:
        rendered = [name for name in rendered if name not in _DEMO_EXTERNAL_TOOLS]
        disabled = [*disabled, *(name for name in _DEMO_EXTERNAL_TOOLS if name not in disabled)]
    return rendered, [str(value) for value in disabled]


def _blocked_domains(toolsets: list[str], toolsets_doc: Mapping[str, Any]) -> list[str]:
    """Sites a profile's toolsets reach through a logged-in browser; its generic browser/web must not."""
    catalog = _mapping(toolsets_doc.get("toolset_catalog", {}), "toolsets.yml toolset_catalog")
    domains: list[str] = []
    for name in toolsets:
        entry = catalog.get(name)
        for domain in (entry.get("website_blocklist") or []) if isinstance(entry, Mapping) else []:
            if domain not in domains:
                domains.append(str(domain))
    return domains


def render_profile_configs(settings: RuntimeSettings) -> dict[str, dict[str, Any]]:
    """Render one Hermes config for every profile declared by profiles.yml."""
    profiles_doc = load_profiles_doc()
    models_doc = load_models_doc()
    toolsets_doc = load_toolsets_doc()
    approvals_doc = load_approvals_doc()
    memory_doc = load_memory_doc()
    bot_desktop_doc = load_bot_desktop_doc()
    bot_desktop_profiles = set(bot_desktop_doc.get("enabled_profiles") or [])
    policies = toolsets_doc.get("profile_toolsets")
    rendered: dict[str, dict[str, Any]] = {}
    for profile_id in list_profile_ids(profiles_doc):
        toolsets, disabled = _profile_toolsets(profile_id, toolsets_doc)
        memory_settings = _profile_memory(profile_id, memory_doc, profiles_doc)
        if memory_settings and "owner_identities" in memory_settings and ("memory" not in toolsets or "memory" in disabled):
            raise ValueError(f"shared Wiki requires existing memory toolset permission for {profile_id}")
        policy = policies.get(profile_id) if isinstance(policies, Mapping) else None
        declared_plugins = policy.get("plugins") if isinstance(policy, Mapping) else None
        base_plugins = (
            [str(name) for name in declared_plugins]
            if isinstance(declared_plugins, list)
            else _enabled_plugin_names(toolsets_doc, profile_id=profile_id)
        )
        profile_config: dict[str, Any] = {
            "model": apply_legacy_model_override(
                resolve_model_block(profile_id, models_doc),
                settings,
            ),
            "toolsets": toolsets,
            "plugins": {
                "enabled": _with_extra_plugins(base_plugins, memory_settings, memory_doc),
                "disabled": list(_DISABLED_PLUGINS),
            },
            "gateway": _media_delivery_gateway_settings(),
            "agent": {"disabled_toolsets": disabled},
        }
        profile_config.update(_discord_display_sections())
        profile_config.update(_governance_sections(profile_id, approvals_doc, models_doc))
        blocked_domains = _blocked_domains(toolsets, toolsets_doc)
        if blocked_domains:
            profile_config["security"]["website_blocklist"] = {"enabled": True, "domains": blocked_domains}
        _apply_memory(profile_config, memory_settings, memory_doc)
        if profile_id in bot_desktop_profiles:
            profile_config["bot_desktop"] = copy.deepcopy(
                dict(_mapping(bot_desktop_doc.get("settings") or {}, "bot_desktop.yml settings"))
            )
        if profile_id == "researcher" and "web" in toolsets and "web" not in disabled:
            profile_config["plugins"]["enabled"].append(RESEARCH_WEB_SEARCH_PLUGIN)
            profile_config["web"] = {
                "search_backend": "secretary-web-search",
                "keyless_rescue": False,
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


def _preserve_allowlisted_plugins(
    config: dict[str, Any], path: Path, allowlist: Mapping[str, Any]
) -> dict[str, Any]:
    if not path.is_file():
        return config
    existing = _load_yaml_document(path.name, path.parent)
    plugins = existing.get("plugins", {})
    enabled = plugins.get("enabled", []) if isinstance(plugins, Mapping) else []
    if not isinstance(enabled, list):
        return config
    rendered_enabled = config["plugins"]["enabled"]
    for name in enabled:
        if isinstance(name, str) and name in allowlist and name not in rendered_enabled:
            rendered_enabled.append(name)
    return config


def _preserve_profile_config_updates(config: dict[str, Any], path: Path) -> dict[str, Any]:
    """Carry over keys Bot Admin set with ``hermes config set`` (official_ops)."""
    from runtime.official_ops import PROFILE_CONFIG_KEYS

    if not path.is_file():
        return config
    existing = _load_yaml_document(path.name, path.parent)
    for dotted, pattern in PROFILE_CONFIG_KEYS.items():
        section, key = dotted.split(".", 1)
        current = existing.get(section)
        value = current.get(key) if isinstance(current, Mapping) else None
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            continue
        if pattern.fullmatch(str(value)):
            config.setdefault(section, {})[key] = value
    return config


def _is_hermes_default_soul(body: str) -> bool:
    try:
        from hermes_cli.default_soul import DEFAULT_SOUL_MD, is_legacy_template_soul
    except ImportError:
        return False
    return body.strip() == DEFAULT_SOUL_MD or is_legacy_template_soul(body)


def _write_profile_soul(home: Path, source: Path, persona: str) -> None:
    target = home / "SOUL.md"
    existing = target.read_text(encoding="utf-8") if target.is_file() else None
    body = existing or ""
    if body.startswith(_PERSONA_START):
        _, boundary, body = existing.partition(_PERSONA_END)
        if not boundary:
            raise ValueError(f"{target}: missing shared persona end marker")
    is_prior_general = source.parent.name == "general" and (
        sha256(body.encode("utf-8")).hexdigest() in _PRIOR_GENERAL_SOUL_DIGESTS
    )
    if not body.strip() or is_prior_general or _is_hermes_default_soul(body):
        body = source.read_text(encoding="utf-8") if source.is_file() else ""
    rendered = f"{_PERSONA_START}{persona}{_PERSONA_END}{body}"
    if rendered != existing:
        if existing is None:
            target.touch(mode=0o640, exist_ok=False)
        target.write_text(rendered, encoding="utf-8")


def _write_opencode_go_credentials(home: Path, config: Mapping[str, Any]) -> None:
    if config["model"]["provider"] == OPENCODE_GO_PROVIDER:
        key = os.environ.get(OPENCODE_GO_KEY_ENV, "").strip()
        if key:
            set_profile_env(home, OPENCODE_GO_KEY_ENV, key, preserve_existing=True)


def _write_general_delegation_skill(home: Path) -> None:
    relative = Path("skills", "general-delegation", "SKILL.md")
    source = CONFIG_DIR.parent / "services" / relative
    target = home / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")


def write_configs(output_root: str | Path, settings: RuntimeSettings) -> None:
    root = Path(output_root)
    souls = CONFIG_DIR.parent / "profiles"
    persona = (souls / "persona.md").read_text(encoding="utf-8").strip()
    if not persona:
        raise ValueError("profiles/persona.md must not be empty")
    profiles_doc = load_profiles_doc()
    validate_bot_desktop_profiles(list_profile_ids(profiles_doc), load_bot_desktop_doc())
    memory_doc = load_memory_doc()
    allowlist = _mapping(
        _load_yaml_document("plugins.yml", CONFIG_DIR.parent / "policy").get("plugins", {}),
        "plugins.yml plugins",
    )
    root.mkdir(parents=True, exist_ok=True)
    gateway_config = _preserve_allowlisted_plugins(
        render_gateway_config(settings), root / "config.yaml", allowlist
    )
    gateway_config = _preserve_profile_config_updates(gateway_config, root / "config.yaml")
    (root / "config.yaml").write_text(
        yaml.safe_dump(gateway_config, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    _write_profile_soul(root, souls / "general" / "SOUL.md", persona)
    _write_general_delegation_skill(root)
    _write_memory_assets(root, _profile_memory("general", memory_doc, profiles_doc), root=True)
    _write_opencode_go_credentials(root, gateway_config)
    plugins_dir = root / "plugins"
    bundled_plugins = (
        {path.name for path in plugins_dir.iterdir() if path.is_dir() and path.name != "model-providers"}
        if plugins_dir.is_dir() else set()
    )
    for profile_id, config in render_profile_configs(settings).items():
        profile_dir = root / "profiles" / profile_id
        profile_dir.mkdir(mode=0o750, parents=True, exist_ok=True)
        config = _preserve_allowlisted_plugins(config, profile_dir / "config.yaml", allowlist)
        config = _preserve_profile_config_updates(config, profile_dir / "config.yaml")
        (profile_dir / "config.yaml").write_text(
            yaml.safe_dump(config, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        _write_profile_soul(profile_dir, souls / profile_id / "SOUL.md", persona)
        if profile_id == "general":
            _write_general_delegation_skill(profile_dir)
        memory_settings = _profile_memory(profile_id, memory_doc, profiles_doc)
        _write_memory_assets(profile_dir, memory_settings)
        enabled = set(config["plugins"]["enabled"])
        if profile_id != "general":
            enabled.discard("secretary_router")
        if memory_settings and "owner_identities" in memory_settings:
            enabled.add("shared-wiki")
        enabled.difference_update(config["plugins"]["disabled"])
        profile_plugins = profile_dir / "plugins"
        existing_links = (
            {path.name for path in profile_plugins.iterdir()
             if path.name != "model-providers" and (path.is_symlink() or path.is_junction())}
            if profile_plugins.is_dir() else set()
        )
        for name in sorted(bundled_plugins | existing_links):
            _link_profile_plugin(root, profile_dir, Path("plugins", name), enabled=name in enabled)
        _write_opencode_go_credentials(profile_dir, config)
        provider = config["model"]["provider"]
        for name in ("cursor", "opencodex"):
            _link_profile_plugin(
                root, profile_dir, Path("plugins", "model-providers", name),
                enabled=provider == name and name not in config["plugins"]["disabled"],
            )
        if provider == "opencodex":
            _write_profile_opencodex_key(profile_dir)


def _link_profile_plugin(root: Path, profile_dir: Path, plugin_path: Path, *, enabled: bool) -> None:
    source = root / plugin_path
    target = profile_dir / plugin_path
    should_link = enabled and source.is_dir()
    junction = target.is_junction()
    if target.is_symlink() or junction:
        destination = (
            target.resolve() if junction
            else Path(os.path.abspath(target.parent / target.readlink()))
        )
        points_to_source = destination == (source.resolve() if junction else Path(os.path.abspath(source)))
        managed_link = points_to_source or Path(*destination.parts[-len(plugin_path.parts):]) == plugin_path
        if (should_link and points_to_source) or (not should_link and not managed_link):
            return
        if junction:
            target.rmdir()
        else:
            target.unlink()
    if not should_link or target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        target.symlink_to(os.path.relpath(source, target.parent), target_is_directory=True)
    except OSError as exc:
        if os.name != "nt" or getattr(exc, "winerror", None) != 1314:
            raise
        from _winapi import CreateJunction

        CreateJunction(str(source.absolute()), str(target.absolute()))


def _write_profile_opencodex_key(home: Path) -> None:
    key = os.environ.get("HERMES_OPENCODEX_KEY", "").strip()
    key_file = os.environ.get("HERMES_OPENCODEX_KEY_FILE", "").strip()
    if not key and key_file:
        key = Path(key_file).read_text(encoding="utf-8").strip()
    if key:
        set_profile_env(home, "HERMES_OPENCODEX_KEY", key, preserve_existing=True)


def _write_memory_assets(home, settings, *, root=False):
    wiki = settings if settings and "owner_identities" in settings else None
    legacy = settings if not wiki else None
    _write_supermemory_json(home, legacy)
    if not root:
        set_profile_env(
            home,
            "SUPERMEMORY_API_KEY",
            os.environ.get("SUPERMEMORY_API_KEY", "").strip() if legacy else None,
        )
    skill = home / "skills" / "shared-wiki-memory" / "SKILL.md"
    metadata = home / "shared-wiki.json"
    if wiki:
        skill.parent.mkdir(parents=True, exist_ok=True)
        source = CONFIG_DIR.parent / "services" / "skills" / "shared-wiki-memory" / "SKILL.md"
        skill.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        metadata.write_text(json.dumps(wiki) + "\n", encoding="utf-8")
    else:
        metadata.unlink(missing_ok=True)
        skill.unlink(missing_ok=True)
    set_profile_env(home, "SHARED_WIKI_TOKEN", os.environ.get("SHARED_WIKI_TOKEN", "").strip() if wiki else None)


def _write_supermemory_json(home: Path, settings: Mapping[str, Any] | None) -> None:
    """Write (or remove) ``<home>/supermemory.json``; it never contains the API key."""
    path = home / "supermemory.json"
    if settings is None:
        path.unlink(missing_ok=True)
        return
    path.write_text(
        json.dumps(dict(settings), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Render minimal Hermes Secretary config")
    parser.add_argument("--output", required=True, help="HERMES_HOME to render")
    args = parser.parse_args()
    write_configs(args.output, RuntimeSettings.from_environment())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
