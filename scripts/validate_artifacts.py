#!/usr/bin/env python3
"""Fail-closed static validator for the Hermes Secretary package."""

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
    "worker",
    "bot_admin",
    "pi",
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
CALLER_IDS: set[str] = set()
CALLER_KINDS = frozenset({"routing_layer"})
EXPECTED_ROLES = frozenset({"orchestrator", "specialist", "moa", "gateway", "admin", "developer"})
EXPECTED_HERMES_PIN = {
    "version": "1.0.0",
    "release": "2026.9.24",
    "commit": "2e0157dd930767521e3f9ed1a7f61a7b59a0576d",
}
FORBIDDEN_PROFILE_FIELDS = frozenset(
    {
        "api_profile",
        "profile_prefix_template",
        "run_path",
        "session_mode",
        "invocation_mode",
        "invoke_profile",
        "secretary_invoke",
        "profile.invoke",
    }
)
CLAUDE_DIRECTSDK_PROVIDER = "claude-subscription-directsdk-experimental"
ALLOWED_MODEL_PROVIDERS = frozenset({"cursor", "opencodex", "opencode-go", CLAUDE_DIRECTSDK_PROVIDER})
MODEL_PROVIDER_SET = "{" + ", ".join(sorted(ALLOWED_MODEL_PROVIDERS)) + "}"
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
    required = root / "schemas" / "specialist-message.schema.json"
    if not required.is_file():
        add_error(errors, "schemas/specialist-message.schema.json", "required specialist message schema is missing")
    for obsolete_name in ("profile-invocation.schema.json", "profile-result.schema.json"):
        if (root / "schemas" / obsolete_name).exists():
            add_error(errors, f"schemas/{obsolete_name}", "obsolete profile invocation schema must be deleted")


def _reject_forbidden_fields(document: Any, path: str, errors: list[str]) -> None:
    """Reject fields and tool names from the removed API overlay."""
    if isinstance(document, dict):
        for key, value in document.items():
            key_text = str(key)
            if key_text in FORBIDDEN_PROFILE_FIELDS:
                add_error(errors, f"{path}.{key_text}", "legacy profile invocation field is forbidden")
            _reject_forbidden_fields(value, f"{path}.{key_text}", errors)
    elif isinstance(document, list):
        for index, value in enumerate(document):
            _reject_forbidden_fields(value, f"{path}[{index}]", errors)
    elif document in FORBIDDEN_PROFILE_FIELDS:
        add_error(errors, path, "legacy profile invocation value is forbidden")


def _validate_hermes_pin(document: Any, path: str, errors: list[str]) -> None:
    if not isinstance(document, dict):
        add_error(errors, path, "must be a mapping")
        return
    for field, expected in EXPECTED_HERMES_PIN.items():
        if document.get(field) != expected:
            add_error(errors, f"{path}.{field}", f"must equal {expected!r}")


def _validate_string_list(value: Any, path: str, errors: list[str]) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        add_error(errors, path, "must be a list of strings")
        return []
    if len(value) != len(set(value)):
        add_error(errors, path, "must not contain duplicates")
    return value


def validate_profiles(
    root: Path, profiles_doc: dict[str, Any], errors: list[str]
) -> set[str]:
    persona = root / "profiles" / "persona.md"
    if not persona.is_file() or not persona.read_text(encoding="utf-8").strip():
        add_error(errors, "profiles/persona.md", "must be a non-empty shared persona")
    _reject_forbidden_fields(profiles_doc, "config/profiles.yml", errors)
    if profiles_doc.get("registry_version") != 3:
        add_error(errors, "config/profiles.yml.registry_version", "must equal 3")
    if profiles_doc.get("schema_version") != "3.0.0":
        add_error(errors, "config/profiles.yml.schema_version", "must equal 3.0.0")
    _validate_hermes_pin(profiles_doc.get("hermes"), "config/profiles.yml.hermes", errors)
    defaults = profiles_doc.get("profile_defaults")
    if not isinstance(defaults, dict):
        add_error(errors, "config/profiles.yml.profile_defaults", "must be a mapping")
        defaults = {}
    if set(defaults.get("allowed_model_providers") or []) != ALLOWED_MODEL_PROVIDERS:
        add_error(
            errors,
            "config/profiles.yml.profile_defaults.allowed_model_providers",
            f"must equal exactly {MODEL_PROVIDER_SET}",
        )

    if "api" in profiles_doc:
        add_error(errors, "config/profiles.yml.api", "API settings are not profile policy")

    profiles_value = profiles_doc.get("profiles", {})
    profiles = profiles_value if isinstance(profiles_value, dict) else {}
    profile_ids = set(profiles)
    # Bot Admin may register additional profiles; the shipped set is required.
    missing_profiles = EXPECTED_PROFILES - profile_ids
    if missing_profiles:
        add_error(
            errors,
            "config/profiles.yml",
            f"required profiles are missing: {sorted(missing_profiles)}",
        )

    binding_names: set[str] = set()
    binding_routes: dict[tuple[str, str, str | None], str] = {}
    required_fields = (
        "display_name",
        "hermes_profile",
        "role",
        "classification_ceiling",
        "toolset_policy",
        "temporal_tools",
        "allowed_capabilities",
        "allowed_initiators",
        "allowed_targets",
        "discord_bindings",
    )
    for profile_id, profile_value in profiles.items():
        profile = profile_value if isinstance(profile_value, dict) else {}
        if not PROFILE_ID_RE.fullmatch(str(profile_id)):
            add_error(errors, f"profiles.{profile_id}", "unsafe profile id")
        for field in required_fields:
            if field not in profile:
                add_error(errors, f"profiles.{profile_id}.{field}", "is required")
        role = profile.get("role")
        if role not in EXPECTED_ROLES:
            add_error(errors, f"profiles.{profile_id}.role", "unknown profile role")
        temporal_tools = _validate_string_list(
            profile.get("temporal_tools"), f"profiles.{profile_id}.temporal_tools", errors
        )
        expected_temporal_tools = [] if profile_id == "discussion_moa" else [TEMPORAL_TOOL]
        if temporal_tools != expected_temporal_tools:
            add_error(
                errors,
                f"profiles.{profile_id}.temporal_tools",
                f"must equal {expected_temporal_tools!r}",
            )
        if "allowed_model_providers" in profile:
            if set(profile.get("allowed_model_providers") or []) != ALLOWED_MODEL_PROVIDERS:
                add_error(
                    errors,
                    f"profiles.{profile_id}.allowed_model_providers",
                    f"must equal exactly {MODEL_PROVIDER_SET}",
                )
        for field in ("allowed_capabilities", "allowed_initiators", "allowed_targets"):
            values = _validate_string_list(profile.get(field), f"profiles.{profile_id}.{field}", errors)
            if field != "allowed_capabilities":
                known = profile_ids | (CALLER_IDS if field == "allowed_initiators" else set())
                unknown = set(values) - known
                if unknown:
                    add_error(
                        errors,
                        f"profiles.{profile_id}.{field}",
                        f"unknown profile references: {sorted(unknown)}",
                    )
        bindings = profile.get("discord_bindings", [])
        if not isinstance(bindings, list):
            add_error(errors, f"profiles.{profile_id}.discord_bindings", "must be a list")
            bindings = []
        for binding in bindings:
            if not isinstance(binding, dict):
                add_error(errors, f"profiles.{profile_id}.discord_bindings", "binding must be a mapping")
                continue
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
        # Worker prompt assets are owned by the Hermes bootstrap/runtime layer;
        # the policy package only declares the worker Bot and its boundaries.
        if profile_id != "worker":
            profile_dir = root / "profiles" / str(profile_id)
            if not (profile_dir / "SOUL.md").is_file():
                add_error(errors, f"profiles/{profile_id}", "missing SOUL.md")
            if (profile_dir / "system-prompt.md").exists():
                add_error(errors, f"profiles/{profile_id}", "system-prompt.md is not read by Hermes; merge it into SOUL.md")

    general_value = profiles.get("general", {})
    general = general_value if isinstance(general_value, dict) else {}
    if general.get("allowed_targets") != [
        "worker",
        "calendar",
        "mail",
        "researcher",
        "analysis",
        "librarian",
        "ops",
        "briefing",
        "bot_admin",
    ]:
        add_error(
            errors,
            "profiles.general.allowed_targets",
            "must include worker and specialists but not discussion",
        )
    calendar_value = profiles.get("calendar", {})
    calendar = calendar_value if isinstance(calendar_value, dict) else {}
    if calendar.get("allowed_initiators") != ["general", "worker", "briefing", "router"]:
        add_error(
            errors,
            "profiles.calendar.allowed_initiators",
            "must equal ['general', 'worker', 'briefing']",
        )

    moa_value = profiles.get("discussion_moa", {})
    moa = moa_value if isinstance(moa_value, dict) else {}
    moa_invariants = {
        "role": "moa",
        "classification_ceiling": "INTERNAL",
        "allowed_initiators": ["discussion"],
        "allowed_targets": [],
        "toolset_policy": "moa_only",
        "temporal_tools": [],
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


def validate_policy_profiles(
    policy_doc: dict[str, Any],
    config_profile_ids: set[str],
    errors: list[str],
) -> set[str]:
    path = "policy/profiles.yml"
    _reject_forbidden_fields(policy_doc, path, errors)
    if "api" in policy_doc:
        add_error(errors, f"{path}.api", "API settings are not profile policy")
    if policy_doc.get("schema_version") != "3.0.0":
        add_error(errors, f"{path}.schema_version", "must equal 3.0.0")
    _validate_hermes_pin(policy_doc.get("hermes"), f"{path}.hermes", errors)
    profiles_value = policy_doc.get("profiles", {})
    profiles = profiles_value if isinstance(profiles_value, dict) else {}
    profile_ids = set(profiles)
    missing_profiles = EXPECTED_PROFILES - profile_ids
    if missing_profiles:
        add_error(errors, path, f"required profiles are missing: {sorted(missing_profiles)}")
    if profile_ids != config_profile_ids:
        add_error(errors, path, "policy profile set must match config/profiles.yml")

    required_fields = (
        "role",
        "classification_ceiling",
        "allowed_capabilities",
        "allowed_initiators",
        "allowed_targets",
    )
    for profile_id, profile_value in profiles.items():
        profile = profile_value if isinstance(profile_value, dict) else {}
        for field in required_fields:
            if field not in profile:
                add_error(errors, f"{path}.profiles.{profile_id}.{field}", "is required")
        if profile.get("role") not in EXPECTED_ROLES:
            add_error(errors, f"{path}.profiles.{profile_id}.role", "unknown profile role")
        for field in ("allowed_capabilities", "allowed_initiators", "allowed_targets"):
            values = _validate_string_list(
                profile.get(field), f"{path}.profiles.{profile_id}.{field}", errors
            )
            if field != "allowed_capabilities":
                known = profile_ids | (CALLER_IDS if field == "allowed_initiators" else set())
                unknown = set(values) - known
                if unknown:
                    add_error(
                        errors,
                        f"{path}.profiles.{profile_id}.{field}",
                        f"unknown profile references: {sorted(unknown)}",
                    )
        bindings = profile.get("discord_bindings", [])
        if not isinstance(bindings, list) or any(
            not isinstance(name, str) or not re.fullmatch(r"^[a-z][a-z0-9-]{0,63}$", name)
            for name in bindings
        ):
            add_error(
                errors,
                f"{path}.profiles.{profile_id}.discord_bindings",
                "must be a list of safe binding names",
            )

    general_value = profiles.get("general", {})
    general = general_value if isinstance(general_value, dict) else {}
    general_targets = general.get("allowed_targets")
    expected_general_targets = [
        "worker",
        "calendar",
        "mail",
        "researcher",
        "analysis",
        "librarian",
        "ops",
        "briefing",
        "bot_admin",
    ]
    if general_targets != expected_general_targets:
        add_error(
            errors,
            f"{path}.profiles.general.allowed_targets",
            "must include worker and specialists but not discussion",
        )
    calendar_value = profiles.get("calendar", {})
    calendar = calendar_value if isinstance(calendar_value, dict) else {}
    calendar_initiators = calendar.get("allowed_initiators")
    if calendar_initiators != ["general", "worker", "briefing", "router"]:
        add_error(
            errors,
            f"{path}.profiles.calendar.allowed_initiators",
            "must equal ['general', 'worker', 'briefing']",
        )
    moa_value = profiles.get("discussion_moa", {})
    moa = moa_value if isinstance(moa_value, dict) else {}
    for field, expected in {
        "role": "moa",
        "classification_ceiling": "INTERNAL",
        "allowed_initiators": ["discussion"],
        "allowed_targets": [],
        "allowed_capabilities": ["discussion.moa"],
        "discord_bindings": [],
    }.items():
        if moa.get(field) != expected:
            add_error(errors, f"{path}.profiles.discussion_moa.{field}", f"must equal {expected!r}")
    return profile_ids


def validate_capability_expectations(
    expectations_doc: dict[str, Any],
    profile_ids: set[str],
    errors: list[str],
) -> None:
    path = "policy/capability-expectations.yml"
    if expectations_doc.get("schema_version") != "3.0.0":
        add_error(errors, f"{path}.schema_version", "must equal 3.0.0")
    profiles_value = expectations_doc.get("profiles", {})
    profiles = profiles_value if isinstance(profiles_value, dict) else {}
    if set(profiles) != profile_ids:
        add_error(errors, f"{path}.profiles", "must cover every profile")
    for profile_id, value in profiles.items():
        profile = value if isinstance(value, dict) else {}
        tools = profile.get("expected_tools")
        if not isinstance(tools, dict) or any(not isinstance(flag, bool) for flag in tools.values()):
            add_error(errors, f"{path}.profiles.{profile_id}.expected_tools", "must map tool names to booleans")

    required_flags = {
        "calendar": {"calendar": True, "time": True, "terminal": False, "gmail": False, "browser": False, "web": False, "ops": False},
        "mail": {"gmail": True, "time": True, "calendar": False},
        "researcher": {"web": True, "browser": True, "calendar": False, "gmail-send": False, "ops": False},
        "general": {"business_credentials": False, "host_root": False},
        "worker": {"kanban": True, "calendar": False, "gmail": False, "business_credentials": False},
        "discussion_moa": {"moa": True, "calendar": False, "gmail": False, "web": False, "terminal": False, "business_credentials": False},
    }
    for profile_id, flags in required_flags.items():
        profile_value = profiles.get(profile_id, {})
        profile = profile_value if isinstance(profile_value, dict) else {}
        tools = profile.get("expected_tools", {})
        if not isinstance(tools, dict):
            continue
        for tool, expected in flags.items():
            if tools.get(tool) is not expected:
                add_error(
                    errors,
                    f"{path}.profiles.{profile_id}.expected_tools.{tool}",
                    f"must equal {expected!r}",
                )
    moa_value = profiles.get("discussion_moa", {})
    moa_profile = moa_value if isinstance(moa_value, dict) else {}
    moa_tools = moa_profile.get("expected_tools", {})
    if isinstance(moa_tools, dict) and moa_tools.get("moa") is True:
        unexpected = {name for name, enabled in moa_tools.items() if name != "moa" and enabled}
        if unexpected:
            add_error(errors, f"{path}.profiles.discussion_moa.expected_tools", "MoA must be the only enabled tool")


def validate_governance(governance_doc: dict[str, Any], errors: list[str]) -> None:
    path = "policy/governance.yml"
    if governance_doc.get("schema_version") != "3.0.0":
        add_error(errors, f"{path}.schema_version", "must equal 3.0.0")
    approvals = governance_doc.get("approval_rules", {})
    if not isinstance(approvals, dict):
        approvals = {}
        add_error(errors, f"{path}.approval_rules", "must be a mapping")
    for rule in ("destructive_profile_delete", "credential_add", "external_mcp", "capability_escalation"):
        value = approvals.get(rule, {})
        rule_doc = value if isinstance(value, dict) else {}
        if rule_doc.get("approval_required") is not True:
            add_error(errors, f"{path}.approval_rules.{rule}", "approval_required must be true")
    prohibitions = governance_doc.get("prohibitions", {})
    if not isinstance(prohibitions, dict):
        prohibitions = {}
    for rule in ("oci_iam_mutation", "arbitrary_shell"):
        value = prohibitions.get(rule, {})
        rule_doc = value if isinstance(value, dict) else {}
        if rule_doc.get("effect") != "deny":
            add_error(errors, f"{path}.prohibitions.{rule}", "must be denied")
    guards_value = governance_doc.get("profile_guards", {})
    guards = guards_value if isinstance(guards_value, dict) else {}
    general_value = guards.get("general", {})
    general = general_value if isinstance(general_value, dict) else {}
    host_root_value = general.get("host_root", {})
    host_root = host_root_value if isinstance(host_root_value, dict) else {}
    if host_root.get("effect") != "deny":
        add_error(errors, f"{path}.profile_guards.general.host_root", "must be denied")


def validate_policy_files(
    root: Path,
    config_profiles: dict[str, Any],
    config_permissions: dict[str, Any],
    errors: list[str],
) -> None:
    policy_dir = root / "policy"
    required = {
        "profiles": policy_dir / "profiles.yml",
        "permissions": policy_dir / "permissions.yml",
        "capability-expectations": policy_dir / "capability-expectations.yml",
        "governance": policy_dir / "governance.yml",
    }
    documents: dict[str, dict[str, Any]] = {}
    for name, path in required.items():
        if not path.is_file():
            add_error(errors, f"policy/{path.name}", "required policy artifact is missing")
            documents[name] = {}
            continue
        value = load_yaml(path)
        if not isinstance(value, dict):
            add_error(errors, f"policy/{path.name}", "must contain a YAML mapping")
            documents[name] = {}
        else:
            documents[name] = value

    config_profiles_value = config_profiles.get("profiles", {})
    config_profiles_map = config_profiles_value if isinstance(config_profiles_value, dict) else {}
    config_profile_ids = set(config_profiles_map)
    policy_profile_ids = validate_policy_profiles(documents["profiles"], config_profile_ids, errors)
    policy_profiles_value = documents["profiles"].get("profiles", {})
    policy_profiles = policy_profiles_value if isinstance(policy_profiles_value, dict) else {}
    for profile_id in sorted(policy_profile_ids & set(config_profiles_map)):
        policy_profile = policy_profiles.get(profile_id, {})
        config_profile = config_profiles_map.get(profile_id, {})
        if not isinstance(policy_profile, dict) or not isinstance(config_profile, dict):
            continue
        for field in (
            "role",
            "classification_ceiling",
            "allowed_capabilities",
            "allowed_initiators",
            "allowed_targets",
        ):
            if policy_profile.get(field) != config_profile.get(field):
                add_error(
                    errors,
                    f"policy/profiles.yml.profiles.{profile_id}.{field}",
                    "must match config/profiles.yml",
                )
    validate_capability_expectations(
        documents["capability-expectations"], policy_profile_ids, errors
    )
    validate_governance(documents["governance"], errors)

    policy_permissions = documents["permissions"]
    if policy_permissions.get("schema_version") != "3.0.0":
        add_error(errors, "policy/permissions.yml.schema_version", "must equal 3.0.0")
    if policy_permissions != config_permissions:
        add_error(errors, "policy/permissions.yml", "must mirror config/permissions.yml")
    permission_profiles = set(policy_permissions.get("profile_permissions", {}))
    if permission_profiles != policy_profile_ids:
        add_error(errors, "policy/permissions.yml.profile_permissions", "must cover every profile")


def validate_models(
    models_doc: dict[str, Any], profile_ids: set[str], errors: list[str]
) -> None:
    if models_doc.get("schema_version") != "3.0.0":
        add_error(errors, "config/models.yml.schema_version", "must equal 3.0.0")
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
            f"must define exactly {MODEL_PROVIDER_SET}",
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

    opencode_go_value = providers.get("opencode-go", {})
    opencode_go = opencode_go_value if isinstance(opencode_go_value, dict) else {}
    opencode_go_contract = {
        "type": "hermes_builtin",
        "enabled": True,
        "base_url": "https://opencode.ai/zen/go/v1",
        "api_mode": "chat_completions",
        "api_key_env": "OPENCODE_GO_API_KEY",
        "auth_type": "api_key",
        "supports_vision": False,
        "supports_native_tools": True,
    }
    for field, expected in opencode_go_contract.items():
        if opencode_go.get(field) != expected:
            add_error(
                errors,
                f"config/models.yml.providers.opencode-go.{field}",
                f"must equal {expected!r}",
            )

    claude_value = providers.get(CLAUDE_DIRECTSDK_PROVIDER, {})
    claude = claude_value if isinstance(claude_value, dict) else {}
    claude_contract = {
        "type": "hermes_model_provider_plugin",
        "plugin_name": CLAUDE_DIRECTSDK_PROVIDER,
        "enabled": True,
        "api_mode": "chat_completions",
        "base_url": f"process://{CLAUDE_DIRECTSDK_PROVIDER}",
        "auth_type": "external_process",
        "supports_vision": False,
        "supports_native_tools": True,
    }
    for field, expected in claude_contract.items():
        if claude.get(field) != expected:
            add_error(
                errors,
                f"config/models.yml.providers.{CLAUDE_DIRECTSDK_PROVIDER}.{field}",
                f"must equal {expected!r}",
            )
    if "api_key_env" in claude:
        add_error(
            errors,
            f"config/models.yml.providers.{CLAUDE_DIRECTSDK_PROVIDER}.api_key_env",
            "Claude Code subscription auth must not use an API key",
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
    if toolsets_doc.get("schema_version") != "3.0.0":
        add_error(errors, "config/toolsets.yml.schema_version", "must equal 3.0.0")
    catalog_value = toolsets_doc.get("toolset_catalog", {})
    catalog_map = catalog_value if isinstance(catalog_value, dict) else {}
    if "secretary_invoke" in catalog_map:
        add_error(errors, "config/toolsets.yml.toolset_catalog.secretary_invoke", "legacy bridge name is forbidden")
    bridge = catalog_map.get("secretary_bridge", {})
    if not isinstance(bridge, dict) or bridge.get("plugin") != "secretary_bridge":
        add_error(errors, "config/toolsets.yml.toolset_catalog.secretary_bridge", "must use secretary_bridge plugin")
    if not isinstance(bridge, dict) or bridge.get("tool_name") != "message_specialist":
        add_error(errors, "config/toolsets.yml.toolset_catalog.secretary_bridge", "must expose message_specialist")
    general_artifacts = catalog_map.get("secretary_general_artifacts")
    if not isinstance(general_artifacts, dict) or general_artifacts.get("only_profiles") != ["general"]:
        add_error(
            errors,
            "config/toolsets.yml.toolset_catalog.secretary_general_artifacts.only_profiles",
            "must equal [general]",
        )
    for toolset_id, entry in catalog_map.items():
        if not isinstance(entry, dict) or "only_profiles" not in entry:
            continue
        only_profiles = entry["only_profiles"]
        if not isinstance(only_profiles, list) or not all(
            isinstance(profile, str) and profile in profile_ids for profile in only_profiles
        ):
            add_error(
                errors,
                f"config/toolsets.yml.toolset_catalog.{toolset_id}.only_profiles",
                "must be a list of registered profile IDs",
            )
    _reject_forbidden_fields(toolsets_doc, "config/toolsets.yml", errors)
    catalog = set(catalog_map)
    policies_value = toolsets_doc.get("profile_toolsets", {})
    policies = policies_value if isinstance(policies_value, dict) else {}
    profiles_value = profiles_doc.get("profiles", {})
    profiles = profiles_value if isinstance(profiles_value, dict) else {}
    if set(policies) != profile_ids:
        add_error(errors, "config/toolsets.yml.profile_toolsets", "must cover every profile")

    for profile_id, policy_value in policies.items():
        policy = policy_value if isinstance(policy_value, dict) else {}
        allowed_value = policy.get("allow", [])
        disabled_value = policy.get("disabled_tools", [])
        allowed = set(allowed_value) if isinstance(allowed_value, list) else set()
        disabled = set(disabled_value) if isinstance(disabled_value, list) else set()
        profile_value = profiles.get(profile_id, {})
        profile = profile_value if isinstance(profile_value, dict) else {}
        profile_temporal_tools = profile.get("temporal_tools", [])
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
        for toolset_id in sorted(allowed & catalog):
            entry = catalog_map[toolset_id]
            only_profiles = entry.get("only_profiles") if isinstance(entry, dict) else None
            if isinstance(only_profiles, list) and profile_id not in only_profiles:
                add_error(
                    errors,
                    f"profile_toolsets.{profile_id}.allow",
                    f"cannot include {toolset_id}: not permitted by only_profiles",
                )
        overlap = allowed & disabled
        if overlap:
            add_error(errors, f"profile_toolsets.{profile_id}", f"allowed tools are also disabled: {sorted(overlap)}")
    expected_bridge_profiles = {"general", "worker", "briefing", "discussion"}
    for profile_id in expected_bridge_profiles:
        policy_value = policies.get(profile_id, {})
        policy = policy_value if isinstance(policy_value, dict) else {}
        if "secretary_bridge" not in policy.get("allow", []):
            add_error(
                errors,
                f"profile_toolsets.{profile_id}.allow",
                "must include secretary_bridge",
            )
    worker_value = policies.get("worker", {})
    worker_policy = worker_value if isinstance(worker_value, dict) else {}
    worker_allowed = set(worker_policy.get("allow", []))
    if "kanban" not in worker_allowed:
        add_error(errors, "profile_toolsets.worker.allow", "must include kanban")
    if worker_allowed & {"secretary_calendar", "secretary_mail"}:
        add_error(errors, "profile_toolsets.worker.allow", "must not include business credential toolsets")

    moa_value = policies.get("discussion_moa", {})
    moa = moa_value if isinstance(moa_value, dict) else {}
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


def _load_required_mapping(root: Path, relative: str, errors: list[str]) -> dict[str, Any]:
    path = root / relative
    if not path.is_file():
        add_error(errors, relative, "required artifact is missing")
        return {}
    value = load_yaml(path)
    if not isinstance(value, dict):
        add_error(errors, relative, "must contain a YAML mapping")
        return {}
    return value



def validate_deployment_bridge(root: Path, errors: list[str]) -> None:
    relative = "deployment/oci/install.sh"
    path = root / relative
    if not path.is_file():
        add_error(errors, relative, "required install script is missing")
        return
    text = path.read_text(encoding="utf-8")
    if "secretary_bridge" not in text:
        add_error(errors, relative, "must install secretary_bridge")
    # The secretary package (including config/ and policy/) is synced into PREFIX
    # as a whole, preserving files the registry applier manages.
    package_sync = 'tar -C "${REPO_ROOT}" "${package_excludes[@]}" -cf - . | tar -C "${PREFIX}"'
    policy_installed = 'cp -a "${REPO_ROOT}/policy/." "${PREFIX}/policy/"' in text or package_sync in text
    config_installed = 'cp -a "${REPO_ROOT}/config/." "${PREFIX}/config/"' in text or package_sync in text
    if not policy_installed:
        add_error(errors, relative, "must install canonical policy/ to PREFIX/policy")
    if not config_installed:
        add_error(errors, relative, "must still install config/ bootstrap overlay")
    if package_sync in text and ".registry-managed" not in text:
        add_error(errors, relative, "design sync must preserve .registry-managed files")
    for line in text.splitlines():
        stripped = line.strip()
        if "secretary_invoke" in stripped and not stripped.startswith("rm -rf"):
            add_error(errors, relative, "must not copy secretary_invoke")
            break


def load_caller_ids(root: Path, errors: list[str]) -> set[str]:
    """Return non-Hermes policy callers declared in policy/callers.yml."""
    path = root / "policy" / "callers.yml"
    if not path.is_file():
        return set()
    document = load_yaml(path)
    callers = document.get("callers") if isinstance(document, dict) else None
    if not isinstance(callers, dict):
        add_error(errors, "policy/callers.yml.callers", "must be a mapping")
        return set()
    return {str(caller_id) for caller_id in callers}


def validate_callers(
    root: Path, profiles_doc: dict[str, Any], profile_ids: set[str], errors: list[str]
) -> None:
    path = root / "policy" / "callers.yml"
    if not path.is_file():
        return
    document = load_yaml(path)
    if document.get("schema_version") != "3.0.0":
        add_error(errors, "policy/callers.yml.schema_version", "must equal 3.0.0")
    callers = document.get("callers") or {}
    profiles_value = profiles_doc.get("profiles", {})
    profiles = profiles_value if isinstance(profiles_value, dict) else {}
    for caller_id, caller in callers.items():
        caller_path = f"policy/callers.yml.callers.{caller_id}"
        if caller_id in profile_ids:
            add_error(errors, caller_path, "must not also be a Hermes profile")
        if not isinstance(caller, dict):
            add_error(errors, caller_path, "must be a mapping")
            continue
        if caller.get("kind") not in CALLER_KINDS:
            add_error(errors, f"{caller_path}.kind", f"must be one of {sorted(CALLER_KINDS)}")
        if caller.get("classification_ceiling") not in {"PUBLIC", "INTERNAL", "CONFIDENTIAL"}:
            add_error(errors, f"{caller_path}.classification_ceiling", "must be PUBLIC, INTERNAL or CONFIDENTIAL")
        targets = set(_validate_string_list(caller.get("allowed_targets"), f"{caller_path}.allowed_targets", errors))
        unknown = targets - profile_ids
        if unknown:
            add_error(errors, f"{caller_path}.allowed_targets", f"unknown profile references: {sorted(unknown)}")
        for profile_id, profile in profiles.items():
            initiators = profile.get("allowed_initiators") or [] if isinstance(profile, dict) else []
            if (caller_id in initiators) != (profile_id in targets):
                add_error(
                    errors,
                    f"profiles.{profile_id}.allowed_initiators",
                    f"must list {caller_id} exactly when it is a {caller_id} target",
                )


def validate_service_models(models_doc: dict[str, Any], errors: list[str]) -> None:
    services = models_doc.get("service_models", {})
    if not isinstance(services, dict):
        add_error(errors, "config/models.yml.service_models", "must be a mapping")
        return
    aliases = models_doc.get("model_aliases") or {}
    providers = models_doc.get("providers") or {}
    for service_id, service in services.items():
        path = f"config/models.yml.service_models.{service_id}"
        alias = service.get("default_alias") if isinstance(service, dict) else None
        entry = aliases.get(alias) if isinstance(alias, str) else None
        if not isinstance(entry, dict):
            add_error(errors, f"{path}.default_alias", "must name a registered model alias")
            continue
        provider = providers.get(entry.get("provider_id"))
        if not isinstance(provider, dict) or provider.get("enabled") is False:
            add_error(errors, f"{path}.default_alias", "must resolve to an enabled provider")
        if "RESTRICTED" in (entry.get("allowed_classifications") or []):
            add_error(errors, f"{path}.default_alias", "must not allow RESTRICTED text")


def validate_discord_routes(root: Path, profile_ids: set[str], errors: list[str]) -> None:
    """Validate Bot Admin managed routes in config/discord-routes.yml."""
    path = root / "config" / "discord-routes.yml"
    if not path.is_file():
        return
    document = load_yaml(path)
    if not isinstance(document, dict) or document.get("schema_version") != "3.0.0":
        add_error(errors, "config/discord-routes.yml.schema_version", "must equal 3.0.0")
        return
    routes = document.get("routes", [])
    if not isinstance(routes, list):
        add_error(errors, "config/discord-routes.yml.routes", "must be a list")
        return
    names: set[str] = set()
    for index, route in enumerate(routes):
        route_path = f"config/discord-routes.yml.routes[{index}]"
        if not isinstance(route, dict):
            add_error(errors, route_path, "must be a mapping")
            continue
        name = route.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,99}", name):
            add_error(errors, f"{route_path}.name", "must be a lowercase route name")
        elif name in names:
            add_error(errors, f"{route_path}.name", "must be unique")
        else:
            names.add(name)
        if route.get("profile") not in profile_ids:
            add_error(errors, f"{route_path}.profile", "must be a registered profile")
        chat_id = str(route.get("chat_id", ""))
        if not re.fullmatch(r"[0-9]{1,30}", chat_id) and chat_id != f"${{created:{name}}}":
            add_error(errors, f"{route_path}.chat_id", "must be a Discord id or a pending ${created:<name>} marker")
        if not isinstance(route.get("enabled", True), bool):
            add_error(errors, f"{route_path}.enabled", "must be a boolean")


def validate_package(root: Path) -> list[str]:
    errors: list[str] = []
    validate_parseable_files(root, errors)
    if errors:
        return errors

    profiles_doc = _load_required_mapping(root, "config/profiles.yml", errors)
    models_doc = _load_required_mapping(root, "config/models.yml", errors)
    toolsets_doc = _load_required_mapping(root, "config/toolsets.yml", errors)
    permissions_doc = _load_required_mapping(root, "config/permissions.yml", errors)
    policy_documents = {
        relative: _load_required_mapping(root, relative, errors)
        for relative in (
            "policy/profiles.yml",
            "policy/permissions.yml",
            "policy/capability-expectations.yml",
            "policy/governance.yml",
        )
    }

    _reject_forbidden_fields(permissions_doc, "config/permissions.yml", errors)
    _reject_forbidden_fields(models_doc, "config/models.yml", errors)
    validate_secret_material(
        {
            "config/profiles.yml": profiles_doc,
            "config/models.yml": models_doc,
            "config/toolsets.yml": toolsets_doc,
            "config/permissions.yml": permissions_doc,
            **policy_documents,
        },
        errors,
    )
    validate_schemas(root, errors)
    CALLER_IDS.clear()
    CALLER_IDS.update(load_caller_ids(root, errors))
    profile_ids = validate_profiles(root, profiles_doc, errors)
    validate_callers(root, profiles_doc, profile_ids, errors)
    validate_discord_routes(root, profile_ids, errors)
    validate_models(models_doc, profile_ids, errors)
    validate_service_models(models_doc, errors)
    validate_toolsets(toolsets_doc, profiles_doc, profile_ids, errors)
    validate_policy_files(root, profiles_doc, permissions_doc, errors)
    validate_openapi(root, errors)
    validate_cursor_direct_package(root, errors)
    validate_opencodex_package(root, errors)
    validate_deployment_bridge(root, errors)

    if permissions_doc.get("schema_version") != "3.0.0":
        add_error(errors, "config/permissions.yml.schema_version", "must equal 3.0.0")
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
