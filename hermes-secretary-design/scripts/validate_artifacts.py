#!/usr/bin/env python3
"""Fail-closed static validator for the Hermes Secretary design package."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

EXPECTED_PROFILES = {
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
}
ALLOWED_MODEL_PROVIDERS = frozenset({"cursor", "opencodex"})
PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
TEMPORAL_TOOL = "secretary_current_datetime"
SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
SKIP_PARSE_DIR_NAMES = frozenset({
    ".git",
    ".venv",
    ".pytest_cache",
    "__pycache__",
    "node_modules",
})


def _is_skippable_parse_path(path: Path, root: Path) -> bool:
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        parts = path.parts
    return any(part in SKIP_PARSE_DIR_NAMES for part in parts)



def load_yaml(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as stream:
        return yaml.safe_load(stream)


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream)


def add_error(errors: list[str], path: str, message: str) -> None:
    errors.append(f"{path}: {message}")


def validate_parseable_files(root: Path, errors: list[str]) -> None:
    for path in sorted(root.rglob("*.json")):
        if _is_skippable_parse_path(path, root):
            continue
        try:
            load_json(path)
        except (OSError, json.JSONDecodeError) as exc:
            add_error(errors, str(path.relative_to(root)), f"invalid JSON: {exc}")

    for pattern in ("*.yml", "*.yaml"):
        for path in sorted(root.rglob(pattern)):
            if _is_skippable_parse_path(path, root):
                continue
            try:
                load_yaml(path)
            except (OSError, yaml.YAMLError) as exc:
                add_error(errors, str(path.relative_to(root)), f"invalid YAML: {exc}")


def validate_schemas(root: Path, errors: list[str]) -> None:
    for path in sorted((root / "schemas").glob("*.json")):
        schema = load_json(path)
        if schema.get("$schema") != SCHEMA_DIALECT:
            add_error(errors, str(path.relative_to(root)), "must use JSON Schema 2020-12")
        if schema.get("type") != "object":
            add_error(errors, str(path.relative_to(root)), "root schema type must be object")
        if not schema.get("$id"):
            add_error(errors, str(path.relative_to(root)), "schema must declare $id")


def validate_profiles(
    root: Path, profiles_doc: dict[str, Any], errors: list[str]
) -> set[str]:
    profiles = profiles_doc.get("profiles", {})
    profile_ids = set(profiles)
    for profile_id, profile in profiles.items():
        temporal_tools = profile.get("temporal_tools")
        if not isinstance(temporal_tools, list) or any(
            not isinstance(tool, str) for tool in temporal_tools
        ):
            add_error(
                errors,
                f"profiles.{profile_id}.temporal_tools",
                "must be a list of tool names",
            )
        expected_temporal_tools = [] if profile_id == "discussion_moa" else [TEMPORAL_TOOL]
        if temporal_tools != expected_temporal_tools:
            add_error(
                errors,
                f"profiles.{profile_id}.temporal_tools",
                f"must equal {expected_temporal_tools!r}",
            )
    if profile_ids != EXPECTED_PROFILES:
        add_error(
            errors,
            "config/profiles.yml",
            f"profile set must be {sorted(EXPECTED_PROFILES)}, got {sorted(profile_ids)}",
        )

    api = profiles_doc.get("api", {})
    if api.get("base_url") != "http://127.0.0.1:8642":
        add_error(errors, "config/profiles.yml.api.base_url", "must be fixed loopback URL")
    if api.get("profile_prefix_template") != "/p/{profile_id}":
        add_error(
            errors,
            "config/profiles.yml.api.profile_prefix_template",
            "must be /p/{profile_id}",
        )

    defaults = profiles_doc.get("profile_defaults", {})
    default_providers = set(defaults.get("allowed_model_providers", []))
    if default_providers != ALLOWED_MODEL_PROVIDERS:
        add_error(
            errors,
            "config/profiles.yml.profile_defaults.allowed_model_providers",
            "must equal exactly {cursor, opencodex}",
        )

    binding_names: set[str] = set()
    binding_routes: dict[tuple[str, str, str | None], str] = {}
    for profile_id, profile in profiles.items():
        if not PROFILE_ID_RE.fullmatch(profile_id):
            add_error(errors, f"profiles.{profile_id}", "unsafe profile id")
        if "allowed_model_providers" in profile:
            profile_providers = set(profile.get("allowed_model_providers") or [])
            if profile_providers != ALLOWED_MODEL_PROVIDERS:
                add_error(
                    errors,
                    f"profiles.{profile_id}.allowed_model_providers",
                    "must equal exactly {cursor, opencodex}",
                )
        api_profile = profile.get("api_profile")
        if api_profile is not None and not PROFILE_ID_RE.fullmatch(str(api_profile)):
            add_error(errors, f"profiles.{profile_id}.api_profile", "unsafe api profile")
        for field in ("allowed_callers", "allowed_targets"):
            unknown = set(profile.get(field, [])) - profile_ids
            if unknown:
                add_error(
                    errors,
                    f"profiles.{profile_id}.{field}",
                    f"unknown profile references: {sorted(unknown)}",
                )
        for binding in profile.get("discord_bindings", []):
            name = binding.get("name")
            if name in binding_names:
                add_error(errors, f"profiles.{profile_id}.discord_bindings", f"duplicate binding {name}")
            binding_names.add(name)
            route_key = (binding.get("guild_id"), binding.get("chat_id"), binding.get("thread_id"))
            if route_key in binding_routes:
                add_error(
                    errors,
                    f"profiles.{profile_id}.discord_bindings",
                    f"route collision with {binding_routes[route_key]} at {route_key!r}",
                )
            else:
                binding_routes[route_key] = f"{profile_id}:{name}"
        profile_dir = root / "profiles" / profile_id
        if not (profile_dir / "SOUL.md").is_file():
            add_error(errors, f"profiles/{profile_id}", "missing SOUL.md")
        if not (profile_dir / "system-prompt.md").is_file():
            add_error(errors, f"profiles/{profile_id}", "missing system-prompt.md")

    moa = profiles.get("discussion_moa", {})
    moa_invariants = {
        "exposure": "internal_only",
        "allowed_callers": ["discussion"],
        "allowed_targets": [],
        "toolset_policy": "moa_only",
        "moa_recursion": "disabled",
        "business_credentials": "none",
        "discord_bindings": [],
    }
    for field, expected in moa_invariants.items():
        if moa.get(field) != expected:
            add_error(
                errors,
                f"profiles.discussion_moa.{field}",
                f"must equal {expected!r}",
            )
    return profile_ids


def validate_models(
    models_doc: dict[str, Any], profile_ids: set[str], errors: list[str]
) -> None:
    providers_value = models_doc.get("providers", {})
    aliases_value = models_doc.get("model_aliases", {})
    if not isinstance(providers_value, dict):
        add_error(errors, "config/models.yml.providers", "must be a mapping")
        providers: dict[str, Any] = {}
    else:
        providers = providers_value
    if not isinstance(aliases_value, dict):
        add_error(errors, "config/models.yml.model_aliases", "must be a mapping")
        aliases: dict[str, Any] = {}
    else:
        aliases = aliases_value

    if set(providers) != ALLOWED_MODEL_PROVIDERS:
        add_error(
            errors,
            "config/models.yml.providers",
            "must define exactly {cursor, opencodex}",
        )

    cursor_value = providers.get("cursor", {})
    cursor = cursor_value if isinstance(cursor_value, dict) else {}
    direct_contract = {
        "type": "hermes_model_provider_plugin",
        "plugin_name": "cursor",
        "api_mode": "chat_completions",
        "base_url": "http://127.0.0.1:8764/v1",
        "api_key_env": "HERMES_CURSOR_DIRECT_KEY",
        "supports_vision": False,
        "supports_native_tools": True,
        "native_tools_via": "hermes_openai_tool_loop",
        "model_catalog_path": "/v1/models",
        "dynamic_models": True,
        "dynamic_model_classifications": ["PUBLIC", "INTERNAL", "CONFIDENTIAL"],
    }
    for field, expected in direct_contract.items():
        if cursor.get(field) != expected:
            add_error(
                errors,
                f"config/models.yml.providers.cursor.{field}",
                f"must equal {expected!r}",
            )

    opencodex_value = providers.get("opencodex", {})
    opencodex = opencodex_value if isinstance(opencodex_value, dict) else {}
    opencodex_contract = {
        "type": "hermes_model_provider_plugin",
        "plugin_name": "opencodex",
        "enabled": True,
        "base_url": "http://127.0.0.1:10100/v1",
        "api_mode": "codex_responses",
        "health_url": "http://127.0.0.1:10100/healthz",
        "api_key_env": "HERMES_OPENCODEX_KEY",
    }
    for field, expected in opencodex_contract.items():
        if opencodex.get(field) != expected:
            add_error(
                errors,
                f"config/models.yml.providers.opencodex.{field}",
                f"must equal {expected!r}",
            )

    composer_alias = "cursor-model-composer-2-5@1"
    composer = aliases.get(composer_alias, {})
    if not isinstance(composer, dict) or (
        composer.get("provider_id") != "cursor"
        or composer.get("upstream_model") != composer_alias
    ):
        add_error(
            errors,
            f"config/models.yml.model_aliases.{composer_alias}",
            "must preserve the certified Composer 2.5 alias across the Hermes boundary",
        )

    for alias, model_value in aliases.items():
        alias_path = f"model_aliases.{alias}"
        if not isinstance(model_value, dict):
            add_error(errors, alias_path, "must be a mapping")
            continue
        provider_id = model_value.get("provider_id")
        if not isinstance(provider_id, str) or provider_id not in ALLOWED_MODEL_PROVIDERS:
            add_error(errors, alias_path, "references unknown provider")
        classifications = model_value.get("allowed_classifications", [])
        if not isinstance(classifications, list):
            classifications = []
        if "RESTRICTED" in classifications:
            add_error(errors, alias_path, "RESTRICTED model egress is forbidden")
        if (
            provider_id == "cursor"
            and "CONFIDENTIAL" in classifications
            and not model_value.get("certification_scope")
        ):
            add_error(
                errors,
                f"{alias_path}.certification_scope",
                "confidential Cursor alias requires explicit certification scope",
            )

    if "profile_model_policies" in models_doc:
        add_error(
            errors,
            "config/models.yml.profile_model_policies",
            "is obsolete; use profile_model_defaults and profile_model_overrides",
        )

    if "profile_model_defaults" not in models_doc:
        add_error(errors, "config/models.yml.profile_model_defaults", "is required")
        defaults: dict[str, Any] = {}
    else:
        defaults_value = models_doc["profile_model_defaults"]
        if not isinstance(defaults_value, dict):
            add_error(
                errors,
                "config/models.yml.profile_model_defaults",
                "must be a mapping",
            )
            defaults = {}
        else:
            defaults = defaults_value

    if "profile_model_overrides" not in models_doc:
        add_error(errors, "config/models.yml.profile_model_overrides", "is required")
        overrides: dict[str, Any] = {}
    else:
        overrides_value = models_doc["profile_model_overrides"]
        if not isinstance(overrides_value, dict):
            add_error(
                errors,
                "config/models.yml.profile_model_overrides",
                "must be a mapping",
            )
            overrides = {}
        else:
            overrides = overrides_value

    def validate_policy(policy: Any, path: str, *, require_fields: bool) -> None:
        if not isinstance(policy, dict):
            add_error(errors, path, "must be a mapping")
            return

        if require_fields and "default_alias" not in policy:
            add_error(errors, f"{path}.default_alias", "is required")
        if "selectable_aliases" not in policy:
            if require_fields:
                add_error(errors, f"{path}.selectable_aliases", "is required")
            selectable: list[Any] = []
        else:
            selectable_value = policy["selectable_aliases"]
            if not isinstance(selectable_value, list):
                add_error(errors, f"{path}.selectable_aliases", "must be a list")
                selectable = []
            else:
                selectable = selectable_value

        string_selectable = {item for item in selectable if isinstance(item, str)}
        invalid_selectable = [item for item in selectable if not isinstance(item, str)]
        if invalid_selectable:
            add_error(
                errors,
                f"{path}.selectable_aliases",
                f"unknown aliases: {invalid_selectable!r}",
            )
        unknown = string_selectable - set(aliases)
        if cursor.get("dynamic_models") is True:
            unknown.discard("cursor-model-*")
        if unknown:
            add_error(
                errors,
                f"{path}.selectable_aliases",
                f"unknown aliases: {sorted(unknown)}",
            )

        default_alias = policy.get("default_alias")
        if "default_alias" in policy and default_alias not in selectable:
            add_error(errors, f"{path}.default_alias", "must be selectable")
        if default_alias is not None:
            if not isinstance(default_alias, str):
                add_error(
                    errors,
                    f"{path}.default_alias",
                    "must resolve to a model alias",
                )
            else:
                default_model = aliases.get(default_alias)
                if not isinstance(default_model, dict):
                    add_error(
                        errors,
                        f"{path}.default_alias",
                        "must resolve to a model alias",
                    )
                else:
                    provider_id = default_model.get("provider_id")
                    if (
                        not isinstance(provider_id, str)
                        or provider_id not in ALLOWED_MODEL_PROVIDERS
                    ):
                        add_error(
                            errors,
                            f"{path}.default_alias",
                            "references unknown provider",
                        )
                    else:
                        provider = providers.get(provider_id)
                        if not isinstance(provider, dict):
                            add_error(
                                errors,
                                f"{path}.default_alias",
                                "references unknown provider",
                            )
                        elif provider.get("enabled") is not True:
                            add_error(
                                errors,
                                f"{path}.default_alias",
                                "provider is disabled",
                            )

        exposes_cursor = any(
            item == "cursor-model-*" and cursor.get("dynamic_models") is True
            or isinstance(aliases.get(item), dict)
            and aliases[item].get("provider_id") == "cursor"
            for item in string_selectable
        )
        if not exposes_cursor:
            add_error(errors, path, "must expose a Cursor alias")

    validate_policy(
        defaults,
        "config/models.yml.profile_model_defaults",
        require_fields=True,
    )

    def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
        merged = dict(base)
        for key, value in override.items():
            if isinstance(merged.get(key), dict) and isinstance(value, dict):
                merged[key] = deep_merge(merged[key], value)
            else:
                merged[key] = value
        return merged

    unknown_override_profiles = set(overrides) - profile_ids
    for profile_id in sorted(unknown_override_profiles):
        add_error(
            errors,
            f"config/models.yml.profile_model_overrides.{profile_id}",
            "references unknown profile",
        )
    for profile_id in sorted(profile_ids):
        override = overrides.get(profile_id, {})
        if not isinstance(override, dict):
            add_error(
                errors,
                f"config/models.yml.profile_model_overrides.{profile_id}",
                "must be a mapping",
            )
            override = {}
        effective = deep_merge(defaults, override)
        validate_policy(
            effective,
            f"config/models.yml.profile_model_overrides.{profile_id}",
            require_fields=True,
        )

    moa_policies = models_doc.get("moa_policies", {})
    if not isinstance(moa_policies, dict):
        add_error(errors, "config/models.yml.moa_policies", "must be a mapping")
        moa_policies = {}
    for policy_id, policy_value in moa_policies.items():
        policy = policy_value if isinstance(policy_value, dict) else {}
        refs = policy.get("reference_model_aliases", [])
        if not isinstance(refs, list) or not 2 <= len(refs) <= 4:
            add_error(errors, f"moa_policies.{policy_id}", "must use 2 to 4 reference aliases")
        refs_set = {ref for ref in refs if isinstance(ref, str)}
        aggregator = policy.get("aggregator_alias")
        unknown = refs_set - set(aliases)
        if not isinstance(aggregator, str) or aggregator not in aliases:
            unknown.add(aggregator if isinstance(aggregator, str) else repr(aggregator))
        if unknown:
            add_error(errors, f"moa_policies.{policy_id}", f"unknown aliases: {sorted(unknown)}")


def validate_cursor_direct_package(root: Path, errors: list[str]) -> None:
    required = (
        "cursor/cursor-direct.env.example",
        "cursor/provider-plugin/cursor/__init__.py",
        "cursor/provider-plugin/cursor/plugin.yaml",
        "cursor/provider-plugin/cursor/runtime/dist/cursor-direct-bridge.mjs",
        "cursor/provider-plugin/cursor/runtime/proto/agent.proto",
        "api/cursor-direct-provider.openapi.yaml",
    )
    for relative in required:
        if not (root / relative).is_file():
            add_error(errors, relative, "required Cursor direct artifact is missing")

    forbidden = (
        "cursor/adapter.py",
        "cursor/cursor-adapter.env.example",
        "cursor/hooks/cursor-proxy-supervisor",
        "scripts/hermes_cursor_adapter.py",
        "api/cursor-adapter.openapi.yaml",
        "deployment/systemd/cursor-api-proxy.service",
        "deployment/systemd/hermes-cursor-adapter.service",
    )
    for relative in forbidden:
        if (root / relative).exists():
            add_error(errors, relative, "legacy Cursor proxy/adapter artifact must be removed")

    lock_path = root / "versions.lock.yml"
    plugin_path = root / "cursor" / "provider-plugin" / "cursor" / "plugin.yaml"
    sync_path = (
        root
        / "cursor"
        / "provider-plugin"
        / "cursor"
        / "runtime"
        / "scripts"
        / "sync-omp-sources.mjs"
    )
    if lock_path.is_file() and plugin_path.is_file() and sync_path.is_file():
        lock = load_yaml(lock_path).get("cursor_direct_provider", {})
        plugin = load_yaml(plugin_path)
        sync_source = sync_path.read_text(encoding="utf-8")
        if plugin.get("version") != lock.get("version"):
            add_error(errors, "versions.lock.yml.cursor_direct_provider.version", "must match plugin")
        for field, label in (
            ("omp_commit", "OMP commit"),
            ("agent_proto_blob", "agent.proto blob"),
        ):
            value = str(lock.get(field, ""))
            if not value or value not in sync_source:
                add_error(
                    errors,
                    f"versions.lock.yml.cursor_direct_provider.{field}",
                    f"{label} is not pinned in sync script",
                )



def validate_opencodex_package(root: Path, errors: list[str]) -> None:
    required = (
        "opencodex/provider-plugin/opencodex/plugin.yaml",
        "opencodex/provider-plugin/opencodex/__init__.py",
    )
    for relative in required:
        if not (root / relative).is_file():
            add_error(errors, relative, "required OpenCodex provider artifact is missing")

def validate_toolsets(
    toolsets_doc: dict[str, Any],
    profiles_doc: dict[str, Any],
    profile_ids: set[str],
    errors: list[str],
) -> None:
    catalog = set(toolsets_doc.get("toolset_catalog", {}))
    policies = toolsets_doc.get("profile_toolsets", {})
    profiles = profiles_doc.get("profiles", {})
    if set(policies) != profile_ids:
        add_error(errors, "config/toolsets.yml.profile_toolsets", "must cover every profile")

    for profile_id, policy in policies.items():
        allowed = set(policy.get("allow", []))
        disabled = set(policy.get("disabled_tools", []))
        profile_temporal_tools = profiles.get(profile_id, {}).get("temporal_tools", [])
        requires_temporal_tool = profile_temporal_tools == [TEMPORAL_TOOL]
        if requires_temporal_tool and TEMPORAL_TOOL not in allowed:
            add_error(
                errors,
                f"profile_toolsets.{profile_id}.allow",
                f"must include {TEMPORAL_TOOL}",
            )
        if not requires_temporal_tool and TEMPORAL_TOOL in allowed:
            add_error(
                errors,
                f"profile_toolsets.{profile_id}.allow",
                f"must not include {TEMPORAL_TOOL}",
            )
        if not requires_temporal_tool and TEMPORAL_TOOL not in disabled:
            add_error(
                errors,
                f"profile_toolsets.{profile_id}.disabled_tools",
                f"must disable {TEMPORAL_TOOL}",
            )
        unknown = allowed - catalog
        if unknown:
            add_error(errors, f"profile_toolsets.{profile_id}.allow", f"unknown toolsets: {sorted(unknown)}")
        overlap = allowed & disabled
        if overlap:
            add_error(errors, f"profile_toolsets.{profile_id}", f"allowed tools are also disabled: {sorted(overlap)}")

    moa = policies.get("discussion_moa", {})
    if moa.get("allow") != ["moa"]:
        add_error(errors, "profile_toolsets.discussion_moa.allow", "must contain only moa")
    if TEMPORAL_TOOL not in moa.get("disabled_tools", []):
        add_error(errors, "profile_toolsets.discussion_moa.disabled_tools", f"must disable {TEMPORAL_TOOL}")
    for field in ("plugins", "mcp_servers", "skills"):
        if moa.get(field) != []:
            add_error(errors, f"profile_toolsets.discussion_moa.{field}", "must be empty")
    if moa.get("credential_scopes") != ["model-provider-only"]:
        add_error(errors, "profile_toolsets.discussion_moa.credential_scopes", "must be model-provider-only")

def validate_openapi(root: Path, errors: list[str]) -> None:
    for path in sorted((root / "api").glob("*.yaml")):
        document = load_yaml(path)
        if not str(document.get("openapi", "")).startswith("3.1."):
            add_error(errors, str(path.relative_to(root)), "must use OpenAPI 3.1")
        if not document.get("paths"):
            add_error(errors, str(path.relative_to(root)), "must declare paths")


def validate_secret_material(documents: dict[str, Any], errors: list[str]) -> None:
    sensitive_key = re.compile(r"(^|_)(api_key|access_token|refresh_token|password|client_secret|private_key)($|_)", re.IGNORECASE)
    safe_suffixes = ("_env", "_file", "_ref", "_reference")

    def walk(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                key_text = str(key)
                child_path = f"{path}.{key_text}"
                if (
                    sensitive_key.search(key_text)
                    and not key_text.lower().endswith(safe_suffixes)
                    and child not in (None, "", "<secret-reference>")
                ):
                    add_error(errors, child_path, "secret material must be stored as an env/file/reference")
                walk(child, child_path)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{path}[{index}]")

    for name, document in documents.items():
        walk(document, name)


def validate_package(root: Path) -> list[str]:
    errors: list[str] = []
    validate_parseable_files(root, errors)
    if errors:
        return errors

    profiles_doc = load_yaml(root / "config" / "profiles.yml")
    models_doc = load_yaml(root / "config" / "models.yml")
    toolsets_doc = load_yaml(root / "config" / "toolsets.yml")
    permissions_doc = load_yaml(root / "config" / "permissions.yml")

    validate_secret_material(
        {
            "config/profiles.yml": profiles_doc,
            "config/models.yml": models_doc,
            "config/toolsets.yml": toolsets_doc,
            "config/permissions.yml": permissions_doc,
        },
        errors,
    )
    validate_schemas(root, errors)
    profile_ids = validate_profiles(root, profiles_doc, errors)
    validate_models(models_doc, profile_ids, errors)
    validate_toolsets(toolsets_doc, profiles_doc, profile_ids, errors)
    validate_openapi(root, errors)
    validate_cursor_direct_package(root, errors)
    validate_opencodex_package(root, errors)

    permission_profiles = set(permissions_doc.get("profile_permissions", {}))
    if permission_profiles != profile_ids:
        add_error(errors, "config/permissions.yml.profile_permissions", "must cover every profile")
    if permissions_doc.get("data_policy", {}).get("cursor", {}).get("RESTRICTED") != "deny":
        add_error(errors, "config/permissions.yml.data_policy.cursor.RESTRICTED", "must be deny")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()

    errors = validate_package(root)
    if errors:
        print(f"validation failed: {len(errors)} issue(s)")
        for error in errors:
            print(f"- {error}")
        return 1

    print("validation passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
