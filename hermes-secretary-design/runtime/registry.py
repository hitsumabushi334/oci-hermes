from __future__ import annotations

"""Plan Bot Admin edits to the oci-hermes policy registry.

Planning is pure: it reads the registry files under ``root``, computes the full
new content of every file it would change, and validates the result on a
disposable copy.  Nothing here writes to ``root``; the privileged applier
(``runtime.registry_applier``) does that after approval.
"""

import copy
import difflib
import hashlib
import importlib.util
import itertools
import re
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from runtime.secret_inbox import can_offer_profile

PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
CHANNEL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,89}$")
CHANNEL_ID_RE = re.compile(r"^[0-9]{1,30}$")
TEMPORAL_TOOL = "secretary_current_datetime"
ROUTER_CALLER = "router"
PROTECTED_PROFILES = frozenset({"general", "bot_admin", "worker", "pi", "discussion_moa"})
# Targets the router may never dispatch to; ceilings below CONFIDENTIAL are
# rejected separately because the router always sends CONFIDENTIAL.
ROUTER_FORBIDDEN_TARGETS = frozenset({"general", "bot_admin", "pi", "discussion_moa"})
PROTECTED_ROUTES = frozenset({"bot-admin-channel"})
ALLOWED_ROLES = frozenset({"specialist", "orchestrator"})
CLASSIFICATIONS = ("PUBLIC", "INTERNAL", "CONFIDENTIAL")
DEFAULT_DISABLED_TOOLS = (
    "terminal",
    "file",
    "browser",
    "discord_admin",
    "code_execution",
    "moa",
    "secretary_control_plane",
    "secretary_calendar",
    "secretary_mail",
    "secretary_ops",
    "secretary_bridge",
    "kanban",
)
_CANDIDATE_KEYS = {
    "action",
    "profile_id",
    "display_name",
    "purpose",
    "role",
    "classification_ceiling",
    "allowed_capabilities",
    "allowed_initiators",
    "toolsets",
    "router_description",
}
_CHANNEL_KEYS = {"action", "name", "profile_id", "channel_id", "archive"}

PROFILES = "config/profiles.yml"
POLICY_PROFILES = "policy/profiles.yml"
TOOLSETS = "config/toolsets.yml"
PERMISSIONS = "config/permissions.yml"
POLICY_PERMISSIONS = "policy/permissions.yml"
EXPECTATIONS = "policy/capability-expectations.yml"
ROUTER = "config/router.yml"
CALLERS = "policy/callers.yml"
ROUTES = "config/discord-routes.yml"
SECRETS = "config/secrets.yml"


class RegistryError(ValueError):
    """A registry candidate was rejected before any file was written."""


@dataclass
class RegistryPlan:
    files: dict[str, str]
    base_hashes: dict[str, str]
    summary: str
    diff: str
    discord_actions: list[dict[str, str]] = field(default_factory=list)


def file_hash(path: Path) -> str:
    """Hash of the current file content, or ``absent`` when it does not exist."""
    if not path.is_file():
        return "absent"
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _dump(document: Any) -> str:
    return yaml.safe_dump(document, allow_unicode=True, sort_keys=False, default_flow_style=False)


class _Workspace:
    """Parsed registry documents plus the set of files that changed."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._docs: dict[str, Any] = {}
        # Leading comment block of each document; YAML parsing drops comments, so keep the operator notes.
        self._headers: dict[str, str] = {}
        self.changed: set[str] = set()
        self.extra_files: dict[str, str] = {}

    def doc(self, relative: str) -> Any:
        if relative not in self._docs:
            path = self.root / relative
            if path.is_file():
                text = path.read_text(encoding="utf-8")
                self._docs[relative] = yaml.safe_load(text) or {}
                lines = text.splitlines(keepends=True)
                header = itertools.takewhile(lambda line: line.startswith("#") or not line.strip(), lines)
                self._headers[relative] = "".join(header)
            elif relative == ROUTES:
                self._docs[relative] = {"schema_version": "3.0.0", "routes": []}
            else:
                raise RegistryError(f"{relative} is missing")
        return self._docs[relative]

    def touch(self, *relatives: str) -> None:
        self.changed.update(relatives)

    def plan(self, summary: str, discord_actions: list[dict[str, str]] | None = None) -> RegistryPlan:
        files = {
            relative: self._headers.get(relative, "") + _dump(self._docs[relative])
            for relative in sorted(self.changed)
        }
        files.update(self.extra_files)
        if not files:
            raise RegistryError("the candidate does not change the registry")
        diff = "".join(
            line
            for relative, content in files.items()
            for line in difflib.unified_diff(
                (self.root / relative).read_text(encoding="utf-8").splitlines(keepends=True)
                if (self.root / relative).is_file()
                else [],
                content.splitlines(keepends=True),
                fromfile=f"a/{relative}",
                tofile=f"b/{relative}",
            )
        )
        plan = RegistryPlan(
            files=files,
            base_hashes={relative: file_hash(self.root / relative) for relative in files},
            summary=summary,
            diff=diff,
            discord_actions=list(discord_actions or []),
        )
        errors = validate_plan(self.root, plan)
        if errors:
            raise RegistryError("registry validation failed: " + "; ".join(errors[:5]))
        return plan


def validate_plan(root: Path, plan: RegistryPlan) -> list[str]:
    """Validate ``plan`` applied to a disposable copy of ``root``."""
    with tempfile.TemporaryDirectory(prefix="registry-plan-") as scratch:
        target = Path(scratch) / "design"
        shutil.copytree(
            root,
            target,
            ignore=shutil.ignore_patterns(".venv", "node_modules", ".git", "__pycache__", "tests"),
        )
        for relative, content in plan.files.items():
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(content, encoding="utf-8")
        return validate_root(target)


def validate_root(root: Path) -> list[str]:
    spec = importlib.util.spec_from_file_location(
        "registry_validator", root / "scripts" / "validate_artifacts.py"
    )
    if spec is None or spec.loader is None:
        return ["scripts/validate_artifacts.py is missing"]
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return list(module.validate_package(root))


def _require_keys(candidate: Mapping[str, Any], allowed: set[str]) -> None:
    unknown = set(candidate) - allowed
    if unknown:
        raise RegistryError(f"unsupported fields: {sorted(unknown)}")


def _profile_id(candidate: Mapping[str, Any]) -> str:
    profile_id = candidate.get("profile_id")
    if not isinstance(profile_id, str) or not PROFILE_ID_RE.fullmatch(profile_id):
        raise RegistryError("a valid profile_id is required")
    return profile_id


def _string_list(value: Any, name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise RegistryError(f"{name} must be a list of strings")
    return [item.strip() for item in value]


def _description(candidate: Mapping[str, Any]) -> str | None:
    value = candidate.get("router_description")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise RegistryError("router_description must be 1-200 characters")
    return value.strip()


# --- registry operations ---------------------------------------------------------


def plan_registry(root: Path | str, candidate: Mapping[str, Any]) -> RegistryPlan:
    root = Path(root)
    if not isinstance(candidate, Mapping):
        raise RegistryError("candidate must be a mapping")
    _require_keys(candidate, _CANDIDATE_KEYS)
    action = candidate.get("action")
    workspace = _Workspace(root)
    profile_id = _profile_id(candidate)
    if action == "register":
        _register(workspace, profile_id, candidate)
        summary = f"register profile {profile_id}"
        if not _offer_secrets(workspace, profile_id):
            summary += " (not offered to /secret: id over 32 characters or 25 profiles already offered)"
    elif action == "unregister":
        _unregister(workspace, profile_id)
        _withdraw_secrets(workspace, profile_id)
        summary = f"unregister profile {profile_id}"
    elif action == "router_add":
        description = _description(candidate)
        if description is None:
            raise RegistryError("router_description is required for router_add")
        _router_add(workspace, profile_id, description)
        summary = f"add {profile_id} to router candidates"
    elif action == "router_remove":
        _router_remove(workspace, profile_id)
        summary = f"remove {profile_id} from router candidates"
    else:
        raise RegistryError("action must be register, unregister, router_add or router_remove")
    return workspace.plan(summary)


def _profiles(workspace: _Workspace) -> tuple[dict[str, Any], dict[str, Any]]:
    return workspace.doc(PROFILES)["profiles"], workspace.doc(POLICY_PROFILES)["profiles"]


def _register(workspace: _Workspace, profile_id: str, candidate: Mapping[str, Any]) -> None:
    config_profiles, policy_profiles = _profiles(workspace)
    if profile_id in config_profiles or profile_id in policy_profiles:
        raise RegistryError(f"profile {profile_id} already exists")
    callers = workspace.doc(CALLERS).get("callers", {})
    if profile_id in callers:
        raise RegistryError(f"{profile_id} is a registered caller")

    display_name = candidate.get("display_name")
    if not isinstance(display_name, str) or not display_name.strip() or len(display_name) > 200:
        raise RegistryError("display_name must be 1-200 characters")
    role = candidate.get("role", "specialist")
    if role not in ALLOWED_ROLES:
        raise RegistryError(f"role must be one of {sorted(ALLOWED_ROLES)}")
    ceiling = candidate.get("classification_ceiling", "CONFIDENTIAL")
    if ceiling not in CLASSIFICATIONS:
        raise RegistryError(f"classification_ceiling must be one of {list(CLASSIFICATIONS)}")
    capabilities = _string_list(candidate.get("allowed_capabilities"), "allowed_capabilities")
    initiators = _string_list(candidate.get("allowed_initiators"), "allowed_initiators")
    unknown_initiators = set(initiators) - set(config_profiles) - set(callers)
    if unknown_initiators:
        raise RegistryError(f"unknown allowed_initiators: {sorted(unknown_initiators)}")
    catalog = workspace.doc(TOOLSETS)["toolset_catalog"]
    toolsets = _string_list(candidate.get("toolsets"), "toolsets")
    unknown_toolsets = set(toolsets) - set(catalog)
    if unknown_toolsets:
        raise RegistryError(f"unknown toolsets: {sorted(unknown_toolsets)}")
    if TEMPORAL_TOOL not in toolsets:
        toolsets.append(TEMPORAL_TOOL)
    description = _description(candidate)
    if description is not None and ceiling != "CONFIDENTIAL":
        raise RegistryError("router candidates must accept CONFIDENTIAL messages")

    base = {
        "display_name": display_name.strip(),
        "role": role,
        "classification_ceiling": ceiling,
        "toolset_policy": profile_id,
        "temporal_tools": [TEMPORAL_TOOL],
        "allowed_capabilities": capabilities,
        "allowed_initiators": initiators,
        "allowed_targets": [],
        "discord_bindings": [],
    }
    config_profiles[profile_id] = {"hermes_profile": profile_id, **base}
    policy_profiles[profile_id] = copy.deepcopy(base)
    workspace.doc(TOOLSETS)["profile_toolsets"][profile_id] = {
        "allow": toolsets,
        "disabled_tools": [tool for tool in DEFAULT_DISABLED_TOOLS if tool not in toolsets],
        "credential_scopes": [],
    }
    permissions = {capability: {"approval_required": True} for capability in capabilities}
    permissions["external.write"] = {"effect": "deny"}
    for relative in (PERMISSIONS, POLICY_PERMISSIONS):
        workspace.doc(relative)["profile_permissions"][profile_id] = copy.deepcopy(permissions)
    workspace.doc(EXPECTATIONS)["profiles"][profile_id] = {
        "expected_tools": {
            "time": True,
            "web": "web" in toolsets,
            "browser": "secretary_research_browser" in toolsets,
            "calendar": False,
            "gmail": False,
            "terminal": False,
            "ops": False,
            "business_credentials": False,
            "host_root": False,
        }
    }
    purpose = candidate.get("purpose") or description or display_name
    if not isinstance(purpose, str) or len(purpose) > 1000:
        raise RegistryError("purpose must be at most 1000 characters")
    workspace.extra_files[f"profiles/{profile_id}/SOUL.md"] = (
        f"# {display_name.strip()}\n\n{purpose.strip()}を担当する。出力は事実中心で簡潔に書き、"
        "承認の案内・ID・日時・エラーは言い換えず正確に残す。\n\n"
        f"# {display_name.strip()} Operating Contract\n\n"
        "現在日時が関係するTurnでは、最初に secretary_current_datetime を呼び出す。\n\n"
        f"担当: {purpose.strip()}\n\n"
        "許可されたToolsetとCapabilityの範囲だけで作業し、範囲外の依頼は needs_clarification として返す。\n"
    )
    workspace.touch(PROFILES, POLICY_PROFILES, TOOLSETS, PERMISSIONS, POLICY_PERMISSIONS, EXPECTATIONS)
    if description is not None:
        _router_add(workspace, profile_id, description)


def _unregister(workspace: _Workspace, profile_id: str) -> None:
    if profile_id in PROTECTED_PROFILES:
        raise RegistryError(f"profile {profile_id} is protected")
    config_profiles, policy_profiles = _profiles(workspace)
    if profile_id not in config_profiles:
        raise RegistryError(f"profile {profile_id} is not registered")
    for profiles in (config_profiles, policy_profiles):
        profiles.pop(profile_id, None)
        for profile in profiles.values():
            for key in ("allowed_initiators", "allowed_targets"):
                if profile_id in (profile.get(key) or []):
                    profile[key] = [item for item in profile[key] if item != profile_id]
    workspace.doc(TOOLSETS)["profile_toolsets"].pop(profile_id, None)
    for relative in (PERMISSIONS, POLICY_PERMISSIONS):
        workspace.doc(relative)["profile_permissions"].pop(profile_id, None)
    workspace.doc(EXPECTATIONS)["profiles"].pop(profile_id, None)
    workspace.touch(PROFILES, POLICY_PROFILES, TOOLSETS, PERMISSIONS, POLICY_PERMISSIONS, EXPECTATIONS)
    router = workspace.doc(ROUTER)
    if profile_id in router.get("candidates", {}):
        _router_remove(workspace, profile_id)
    for caller in workspace.doc(CALLERS).get("callers", {}).values():
        if profile_id in caller.get("allowed_targets", []):
            caller["allowed_targets"] = [item for item in caller["allowed_targets"] if item != profile_id]
            workspace.touch(CALLERS)
    routes = workspace.doc(ROUTES)
    kept = [route for route in routes.get("routes", []) if route.get("profile") != profile_id]
    if len(kept) != len(routes.get("routes", [])):
        routes["routes"] = kept
        workspace.touch(ROUTES)


def _offer_secrets(workspace: _Workspace, profile_id: str) -> bool:
    """List a new profile in secrets.yml so `/secret` can write its `.env`; False when it cannot fit."""
    secrets = workspace.doc(SECRETS)
    profiles = list(secrets.get("profiles") or [])
    if profile_id in profiles:
        return True
    if not can_offer_profile(profile_id, len(profiles)):
        return False
    secrets["profiles"] = [*profiles, profile_id]
    workspace.touch(SECRETS)
    return True


def _withdraw_secrets(workspace: _Workspace, profile_id: str) -> None:
    secrets = workspace.doc(SECRETS)
    profiles = list(secrets.get("profiles") or [])
    if profile_id in profiles:
        secrets["profiles"] = [item for item in profiles if item != profile_id]
        workspace.touch(SECRETS)


def _router_add(workspace: _Workspace, profile_id: str, description: str) -> None:
    if profile_id in ROUTER_FORBIDDEN_TARGETS:
        raise RegistryError(f"{profile_id} cannot be a router target")
    config_profiles, policy_profiles = _profiles(workspace)
    if profile_id not in config_profiles:
        raise RegistryError(f"profile {profile_id} is not registered")
    if config_profiles[profile_id].get("classification_ceiling") != "CONFIDENTIAL":
        raise RegistryError("router targets must accept CONFIDENTIAL messages")
    router = workspace.doc(ROUTER)
    router.setdefault("candidates", {})[profile_id] = description
    caller = workspace.doc(CALLERS)["callers"][ROUTER_CALLER]
    if profile_id not in caller["allowed_targets"]:
        caller["allowed_targets"].append(profile_id)
    for profiles in (config_profiles, policy_profiles):
        initiators = profiles[profile_id].setdefault("allowed_initiators", [])
        if ROUTER_CALLER not in initiators:
            initiators.append(ROUTER_CALLER)
    workspace.touch(ROUTER, CALLERS, PROFILES, POLICY_PROFILES)


def _router_remove(workspace: _Workspace, profile_id: str) -> None:
    router = workspace.doc(ROUTER)
    if profile_id not in router.get("candidates", {}):
        raise RegistryError(f"{profile_id} is not a router candidate")
    del router["candidates"][profile_id]
    caller = workspace.doc(CALLERS)["callers"][ROUTER_CALLER]
    caller["allowed_targets"] = [item for item in caller["allowed_targets"] if item != profile_id]
    config_profiles, policy_profiles = _profiles(workspace)
    for profiles in (config_profiles, policy_profiles):
        profile = profiles.get(profile_id)
        if profile is not None:
            profile["allowed_initiators"] = [
                item for item in profile.get("allowed_initiators") or [] if item != ROUTER_CALLER
            ]
    workspace.touch(ROUTER, CALLERS, PROFILES, POLICY_PROFILES)


# --- Discord channel operations ---------------------------------------------------


def plan_discord_channel(root: Path | str, candidate: Mapping[str, Any]) -> RegistryPlan:
    root = Path(root)
    if not isinstance(candidate, Mapping):
        raise RegistryError("candidate must be a mapping")
    _require_keys(candidate, _CHANNEL_KEYS)
    workspace = _Workspace(root)
    routes_doc = workspace.doc(ROUTES)
    routes: list[dict[str, Any]] = routes_doc.setdefault("routes", [])
    action = candidate.get("action")

    if action in {"create", "bind"}:
        profile_id = _profile_id(candidate)
        if profile_id not in workspace.doc(PROFILES)["profiles"]:
            raise RegistryError(f"profile {profile_id} is not registered")
        raw_name = candidate.get("name")
        if not isinstance(raw_name, str) or not CHANNEL_NAME_RE.fullmatch(raw_name):
            raise RegistryError("name must be a lowercase Discord channel name")
        route_name = raw_name if raw_name.endswith("-channel") else f"{raw_name}-channel"
        if any(route.get("name") == route_name for route in routes) or route_name in PROTECTED_ROUTES:
            raise RegistryError(f"route {route_name} already exists")
        if action == "create":
            chat_id = f"${{created:{route_name}}}"
            actions = [{"op": "create", "name": raw_name, "route": route_name}]
        else:
            chat_id = candidate.get("channel_id")
            if not isinstance(chat_id, str) or not CHANNEL_ID_RE.fullmatch(chat_id):
                raise RegistryError("channel_id must be a Discord snowflake")
            actions = []
        routes.append({"name": route_name, "chat_id": chat_id, "profile": profile_id, "enabled": True})
        workspace.touch(ROUTES)
        return workspace.plan(f"{action} Discord route {route_name} for {profile_id}", actions)

    if action == "unbind":
        route_name = candidate.get("name")
        if not isinstance(route_name, str) or route_name in PROTECTED_ROUTES:
            raise RegistryError("this route cannot be unbound")
        matches = [route for route in routes if route.get("name") == route_name]
        if not matches:
            raise RegistryError(f"route {route_name} is not managed by the registry")
        routes_doc["routes"] = [route for route in routes if route.get("name") != route_name]
        workspace.touch(ROUTES)
        archive = candidate.get("archive", True)
        if not isinstance(archive, bool):
            raise RegistryError("archive must be a boolean")
        actions = (
            [{"op": "archive", "channel_id": str(matches[0]["chat_id"]), "route": route_name}]
            if archive
            else []
        )
        return workspace.plan(f"unbind Discord route {route_name}", actions)

    raise RegistryError("action must be create, bind or unbind")
