from __future__ import annotations

"""Policy boundary for the Hermes control-plane plugin.

Hermes remains the configuration/runtime owner. This module validates typed
candidates, retains preview plans, and after approval executes OfficialHermesOps.
Every apply attempt is persisted to an audit database with the official argv,
CLI output, and a verification result.  Verification does not yet inspect real
Hermes runtime state; it records whether the configured verifier accepted the
result, so this boundary is audit-ready but not a full production DoD.
"""

import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml

from runtime.approval_token import ApprovalService, ApprovalValidationError
from runtime.registry import PROTECTED_PROFILES as REGISTRY_PROTECTED_PROFILES
from runtime.registry import RegistryError, plan_discord_channel, plan_registry
from runtime.registry_applier import (
    ALLOWED_RESTART_UNITS,
    DEFAULT_RESTART_UNIT,
    DEFAULT_ROOT,
    DEFAULT_SPOOL,
    REQUEST_ID_RE,
    enqueue_request,
    enqueue_restart_request,
)
from runtime.official_ops import (
    GIT_SHA_RE,
    PLUGIN_IDENTIFIER_RE,
    PLUGIN_NAME_RE,
    PROFILE_CONFIG_KEYS,
    PROFILE_ID_RE,
    OfficialHermesOps,
    OfficialOpError,
    OfficialOpUnsupported,
    argv_for,
    redact_text,
)

OPERATIONS = (
    "bot",
    "profile",
    "tool",
    "model",
    "cron",
    "gateway",
    "screen",
    "registry",
    "discord_channel",
)
# Registry operations edit the installed oci-hermes policy; a root applier
# consumes the approved request, so apply here only queues it.
REGISTRY_OPERATIONS = {"registry": plan_registry, "discord_channel": plan_discord_channel}
# Profiles that Bot Admin may never delete or park (the registry's protected
# set plus the operations bot that has to stay reachable).
PROTECTED_PROFILES = frozenset(REGISTRY_PROTECTED_PROFILES | {"general", "bot_admin", "ops"})
_PROFILE_ACTIONS = {"create", "clone", "delete", "enable", "disable", "update"}
_PLAN_PATTERN = re.compile(r"^plan_[a-f0-9]{32}$")
_FORBIDDEN_KEYS = {
    "command",
    "cmd",
    "argv",
    "shell",
    "shell_command",
    "executable",
    "stdin",
    "hermes_home",
    "state_db",
}
_SECRET_VALUE_KEYS = {
    "secret",
    "token",
    "password",
    "cookie",
    "api_key",
    "access_token",
    "refresh_token",
    "credential",
    "credentials",
    "credential_values",
}


class ControlPlaneError(ValueError):
    """A candidate or apply request failed closed at the policy boundary."""


class ControlPlane:
    def __init__(
        self,
        ops: OfficialHermesOps | None = None,
        *,
        audit_db: Path | str | None = None,
        approval_service: ApprovalService | None = None,
        registry_root: Path | str | None = None,
        registry_spool: Path | str | None = None,
    ) -> None:
        self._plans: dict[str, dict[str, Any]] = {}
        self._registry_root = Path(
            registry_root or os.environ.get("CONTROL_PLANE_REGISTRY_ROOT") or DEFAULT_ROOT
        )
        self._registry_spool = Path(
            registry_spool or os.environ.get("CONTROL_PLANE_REGISTRY_SPOOL") or DEFAULT_SPOOL
        )
        # Lazy: importing the plugin must not fail when CONTROL_PLANE_HERMES_HOME
        # is not configured. Only apply (not preview) requires the ops boundary.
        self._ops = ops
        self._audit_db = _audit_db_path(audit_db)
        _init_audit_db(self._audit_db)
        if approval_service is not None:
            # A configured HMAC service without a durable nonce store is a
            # replay oracle; reject it at construction rather than at apply.
            if getattr(approval_service, "_secret", None) and approval_service._db_path is None:
                raise ControlPlaneError("approval service requires durable nonce storage")
            self._approval = approval_service
        else:
            self._approval = ApprovalService(db_path=self._audit_db)

    def _get_ops(self) -> OfficialHermesOps:
        if self._ops is None:
            self._ops = OfficialHermesOps()
        return self._ops

    @property
    def plans(self) -> Mapping[str, Mapping[str, Any]]:
        return self._plans

    @property
    def audit_db(self) -> Path:
        return self._audit_db

    def preview(self, operation: str, candidate: Mapping[str, Any]) -> dict[str, Any]:
        if operation not in OPERATIONS:
            raise ControlPlaneError("control-plane operation is not allowlisted")
        normalized = self._validate_target(operation, _validate_candidate(candidate))
        digest = candidate_digest(operation, normalized)
        candidate_hash = f"sha256:{digest}"
        plan_id = f"plan_{digest[:32]}"
        registry_plan = None
        if operation in REGISTRY_OPERATIONS:
            try:
                registry_plan = REGISTRY_OPERATIONS[operation](self._registry_root, normalized)
            except RegistryError as exc:
                raise ControlPlaneError(str(exc)) from exc
        spool = "restart" if _is_service_restart(operation, normalized) else None
        self._plans[plan_id] = {
            "operation": operation,
            "candidate": normalized,
            "candidate_hash": candidate_hash,
            "registry_plan": registry_plan,
            "spool": spool,
        }
        result = {
            "success": True,
            "status": "preview",
            "operation": operation,
            "plan_id": plan_id,
            "candidate_hash": candidate_hash,
            "candidate": dict(normalized),
            "approval_required": True,
        }
        if spool == "restart":
            result["summary"] = (
                f"restart {normalized['unit']} (whole gateway, all profiles) via the privileged applier"
            )
        if registry_plan is not None:
            result.update(
                summary=registry_plan.summary,
                diff=registry_plan.diff,
                discord_actions=registry_plan.discord_actions,
                files=sorted(registry_plan.files),
            )
        return result

    def apply(self, operation: str, plan_id: Any, approval_id: Any = None) -> dict[str, Any]:
        operation_name = operation if isinstance(operation, str) else "invalid"
        plan_key = plan_id if isinstance(plan_id, str) else "invalid"
        approval_raw = (
            approval_id.strip()
            if isinstance(approval_id, str) and approval_id.strip()
            else "missing"
        )
        audit_approval_id = _audit_approval_id(approval_raw)

        def deny(
            message: str,
            *,
            status: str,
            candidate_hash: str = "unavailable",
            approval_info: dict[str, Any] | None = None,
        ) -> None:
            self._persist_audit(
                plan_id=plan_key,
                operation=operation_name if operation_name in OPERATIONS else "invalid",
                candidate_hash=candidate_hash,
                approval_id=audit_approval_id,
                status=status,
                official=None,
                error=message,
                verification={"verified": False, "reason": status},
                approval_info=approval_info,
            )
            raise ControlPlaneError(message)

        if operation not in OPERATIONS:
            deny("control-plane operation is not allowlisted", status="invalid_request")
        if not isinstance(plan_id, str) or not _PLAN_PATTERN.fullmatch(plan_id):
            deny("a valid preview plan_id is required", status="invalid_request")
        plan = self._plans.get(plan_id)
        if plan is None or plan["operation"] != operation:
            deny(
                "preview plan is unavailable or has a different operation",
                status="unavailable_plan",
            )
        if not isinstance(approval_id, str) or not approval_id.strip():
            deny(
                "approval_id is required before apply",
                status="invalid_request",
                candidate_hash=plan["candidate_hash"],
            )
        candidate = plan["candidate"]
        candidate_hash = plan["candidate_hash"]
        approval = approval_id.strip()
        # Policy (protected profiles, plugin pins, bot_desktop) may have changed
        # since preview; re-check before the approval is consumed.
        try:
            current = self._validate_target(operation, _validate_candidate(candidate))
        except ControlPlaneError as exc:
            deny(f"target policy rejects the plan: {exc}", status="policy_changed", candidate_hash=candidate_hash)
        if current != candidate:
            deny("target policy changed since preview", status="policy_changed", candidate_hash=candidate_hash)

        approval_info: dict[str, Any] | None = None
        approval_error: str | None = None

        try:
            approval_info = self._approval.validate_and_consume(
                plan_id=plan_id,
                plan_hash=candidate_hash,
                approval_id=approval,
            )
        except ApprovalValidationError as exc:
            approval_error = str(exc)
            self._persist_audit(
                plan_id=plan_id,
                operation=operation,
                candidate_hash=candidate_hash,
                approval_id=audit_approval_id,
                status="approval_failed",
                official=None,
                error=approval_error,
                verification={"verified": False, "reason": "approval_validation_failed"},
                approval_info=None,
            )
            raise ControlPlaneError(approval_error) from exc

        # Approval is valid.  Atomically reserve the plan so a concurrent apply
        # of the same plan cannot double-execute the side effect.
        reserved = self._plans.pop(plan_id, None)
        if reserved is not plan:
            self._persist_audit(
                plan_id=plan_id,
                operation=operation,
                candidate_hash=candidate_hash,
                approval_id=audit_approval_id,
                status="concurrent_loss",
                official=None,
                error="preview plan was consumed by another apply",
                verification={"verified": False, "reason": "concurrent_loss"},
                approval_info=approval_info,
            )
            raise ControlPlaneError("preview plan was consumed by another apply")

        if plan.get("registry_plan") is not None or plan.get("spool") == "restart":
            return self._queue_registry(plan, plan_id, audit_approval_id, approval_info, approval)

        official: dict[str, Any] | None = None
        exc_message: str | None = None

        ops: OfficialHermesOps | None = None
        argv: list[str] | None = None
        try:
            ops = self._get_ops()
            argv = list(argv_for(operation, candidate, hermes_bin=ops.hermes_bin))
            official = ops.execute(operation, candidate)
        except OfficialOpUnsupported as exc:
            # No side effects: restore the plan so a corrected request can retry.
            self._plans[plan_id] = plan
            exc_message = str(exc)
            result: dict[str, Any] = {
                "success": False,
                "status": "unsupported_official_op",
                "operation": operation,
                "plan_id": plan_id,
                "approval_id": approval_info.get("nonce") if approval_info else audit_approval_id,
                "message": exc_message,
            }
            verification = {"verified": False, "reason": "unsupported_official_op"}
            self._persist_audit(
                plan_id=plan_id,
                operation=operation,
                candidate_hash=candidate_hash,
                approval_id=audit_approval_id,
                status=result["status"],
                official=official,
                error=exc_message,
                verification=verification,
                approval_info=approval_info,
            )
            return {**result, "verification": verification}
        except Exception as exc:
            exc_message = str(exc)
            # Keep whatever argv we were able to construct for forensics.
            failed_official = official if official is not None else ({"argv": argv} if argv else None)
            self._persist_audit(
                plan_id=plan_id,
                operation=operation,
                candidate_hash=candidate_hash,
                approval_id=audit_approval_id,
                status="failed",
                official=failed_official,
                error=exc_message,
                verification={"verified": False, "reason": "official_op_error"},
                approval_info=approval_info,
            )
            raise ControlPlaneError(exc_message) from exc

        if ops is None or official is None:
            raise ControlPlaneError("control-plane ops boundary is unavailable")

        if official.get("status") == "failed":
            verification = {"verified": False, "reason": "cli_exit_nonzero", "method": "none"}
            error = f"hermes exited {official.get('exit_code')}: {official.get('stderr') or ''}".strip()
            self._persist_audit(
                plan_id=plan_id,
                operation=operation,
                candidate_hash=candidate_hash,
                approval_id=audit_approval_id,
                status="failed",
                official=official,
                error=error,
                verification=verification,
                approval_info=approval_info,
            )
            return {
                "success": False,
                "status": "failed",
                "operation": operation,
                "plan_id": plan_id,
                "approval_id": approval_info.get("nonce") if approval_info else audit_approval_id,
                "exit_code": official.get("exit_code"),
                "stderr": official.get("stderr"),
                "official": official,
                "verification": verification,
            }

        try:
            verification = ops.verify(operation, candidate, official)
        except Exception as exc:
            verification = {
                "verified": False,
                "reason": f"verifier_failed:{type(exc).__name__}",
                "method": "none",
            }
            try:
                self._persist_audit(
                    plan_id=plan_id,
                    operation=operation,
                    candidate_hash=candidate_hash,
                    approval_id=audit_approval_id,
                    status="verification_failed",
                    official=official,
                    error=str(exc),
                    verification=verification,
                    approval_info=approval_info,
                )
            except Exception as persist_exc:
                raise ControlPlaneError(
                    f"CLI succeeded but verification failed: {exc}; "
                    f"audit persist also failed: {persist_exc}"
                ) from persist_exc
            raise ControlPlaneError(f"CLI succeeded but verification failed: {exc}") from exc

        try:
            self._persist_audit(
                plan_id=plan_id,
                operation=operation,
                candidate_hash=candidate_hash,
                approval_id=audit_approval_id,
                status="applied",
                official=official,
                error=None,
                verification=verification,
                approval_info=approval_info,
            )
        except Exception as exc:
            # Audit write failed after the official side effect.  Re-raise as a
            # ControlPlaneError; the caller must treat the apply state as
            # partially applied until audit is repaired.
            raise ControlPlaneError(
                f"apply succeeded but audit persist failed: {exc}"
            ) from exc
        return {
            "success": True,
            "status": "applied",
            "operation": operation,
            "plan_id": plan_id,
            "approval_id": approval_info.get("nonce") if approval_info else audit_approval_id,
            "official": official,
            "verification": verification,
        }

    def _queue_registry(
        self,
        plan: Mapping[str, Any],
        plan_id: str,
        audit_approval_id: str,
        approval_info: dict[str, Any] | None,
        approval_token: str,
    ) -> dict[str, Any]:
        operation = plan["operation"]
        approval = {
            "plan_id": plan_id,
            "candidate_hash": plan["candidate_hash"],
            "approver": (approval_info or {}).get("approver"),
            "nonce": (approval_info or {}).get("nonce"),
        }
        binding = {
            "operation": operation,
            "candidate": plan["candidate"],
            "plan_id": plan_id,
            "candidate_hash": plan["candidate_hash"],
            "approval_token": approval_token,
        }
        try:
            if plan.get("spool") == "restart":
                request = enqueue_restart_request(
                    self._registry_spool,
                    unit=plan["candidate"]["unit"],
                    approval=approval,
                    binding=binding,
                )
            else:
                request = enqueue_request(
                    plan["registry_plan"], self._registry_spool, approval=approval, binding=binding
                )
        except Exception as exc:
            self._persist_audit(
                plan_id=plan_id,
                operation=operation,
                candidate_hash=plan["candidate_hash"],
                approval_id=audit_approval_id,
                status="failed",
                official=None,
                error=f"registry enqueue failed: {type(exc).__name__}",
                verification={"verified": False, "reason": "enqueue_failed"},
                approval_info=approval_info,
            )
            raise ControlPlaneError("registry request could not be queued") from exc
        # ``output`` keeps the request id so request_status can resolve a
        # plan_id from disk after the gateway (and its in-memory plans) restarts.
        official = {"registry_request": request.name, "output": request.stem}
        verification = {"verified": False, "reason": "queued_for_privileged_applier"}
        self._persist_audit(
            plan_id=plan_id,
            operation=operation,
            candidate_hash=plan["candidate_hash"],
            approval_id=audit_approval_id,
            status="queued",
            official=official,
            error=None,
            verification=verification,
            approval_info=approval_info,
        )
        return {
            "success": True,
            "status": "queued",
            "operation": operation,
            "plan_id": plan_id,
            "request_id": request.stem,
            "verification": verification,
        }

    def _validate_target(self, operation: str, candidate: dict[str, Any]) -> dict[str, Any]:
        """Normalize and enforce target policy for a typed candidate."""
        normalized = dict(candidate)
        root = self._registry_root

        if operation in {"bot", "profile"}:
            action = str(normalized.get("action") or ("create" if operation == "bot" else "")).strip().lower()
            if operation == "bot" and not action:
                action = "create"
            if action in {"use", "patch"}:
                raise ControlPlaneError(f"unsupported profile action: {action}")
            profile_id = _require_named_profile(normalized, "profile_id", "bot_id", "id")
            # Orphan cleanup: delete may target a Hermes-side profile that is no longer
            # listed in policy/profiles.yml. Existence is left to Hermes; we only block
            # protected/reserved ids. update/disable/enable still require the policy entry.
            if action in {"disable", "enable", "update"}:
                _require_known_profile(root, profile_id)
            if action in {"delete", "disable"} and profile_id in PROTECTED_PROFILES:
                raise ControlPlaneError(f"profile {profile_id!r} is protected")
            if action == "update":
                key = normalized.get("key")
                if not isinstance(key, str) or key not in PROFILE_CONFIG_KEYS:
                    raise ControlPlaneError(f"profile config key {key!r} is not allowlisted")
                pattern = PROFILE_CONFIG_KEYS[key]
                value = normalized.get("value")
                if isinstance(value, bool) or not isinstance(value, (str, int)):
                    raise ControlPlaneError("profile config value must be a string or integer")
                if not pattern.fullmatch(str(value).strip()):
                    raise ControlPlaneError(f"value for {key} contains unsupported characters")
                normalized["value"] = str(value).strip()
            try:
                argv_for(operation, normalized, hermes_bin="hermes")
            except OfficialOpUnsupported:
                pass
            except OfficialOpError as exc:
                raise ControlPlaneError(str(exc)) from None
            return normalized

        if operation == "model":
            profile_id = _require_named_profile(normalized, "profile_id")
            _require_known_profile(root, profile_id)
            try:
                argv_for(operation, normalized, hermes_bin="hermes")
            except OfficialOpError as exc:
                raise ControlPlaneError(str(exc)) from None
            return normalized

        if operation == "cron":
            target = normalized.get("target_profile")
            if isinstance(target, str) and PROFILE_ID_RE.fullmatch(target):
                if target == "default":
                    raise ControlPlaneError("the default (host) profile is not addressable here")
                _require_known_profile(root, target)
            try:
                argv_for(operation, normalized, hermes_bin="hermes")
            except OfficialOpError as exc:
                raise ControlPlaneError(str(exc)) from None
            return normalized

        if operation == "tool":
            profile_id = _require_named_profile(normalized, "profile_id")
            _require_known_profile(root, profile_id)
            plugin = normalized.get("plugin")
            if not isinstance(plugin, str) or not PLUGIN_NAME_RE.fullmatch(plugin):
                raise ControlPlaneError("a valid plugin name is required")
            allow = _plugin_allowlist(root)
            pin = allow.get(plugin)
            if pin is None:
                raise ControlPlaneError(f"plugin {plugin!r} is not on the allowlist")
            if not GIT_SHA_RE.fullmatch(pin["ref"]):
                raise ControlPlaneError(f"plugin {plugin!r} is not pinned to a 40-character commit SHA")
            action = str(normalized.get("action") or "").strip().lower()
            # enable reinstalls the pin first (official_ops), so bind it too.
            if action in {"install", "enable"}:
                if "identifier" in normalized and normalized["identifier"] != pin["identifier"]:
                    raise ControlPlaneError("plugin identifier is not on the allowlist")
                if "ref" in normalized and normalized["ref"] != pin["ref"]:
                    raise ControlPlaneError("plugin ref is not on the allowlist")
                normalized["identifier"] = pin["identifier"]
                normalized["ref"] = pin["ref"]
            try:
                argv_for(operation, normalized, hermes_bin="hermes")
            except OfficialOpError as exc:
                raise ControlPlaneError(str(exc)) from None
            return normalized

        if operation == "screen":
            profile_id = _require_named_profile(normalized, "profile_id")
            _require_known_profile(root, profile_id)
            if profile_id not in _bot_desktop_profiles(root):
                raise ControlPlaneError(f"profile {profile_id!r} is not enabled for bot_desktop")
            try:
                argv_for(operation, normalized, hermes_bin="hermes")
            except OfficialOpError as exc:
                raise ControlPlaneError(str(exc)) from None
            return normalized

        if operation == "gateway":
            action = str(normalized.get("action") or "").strip().lower()
            if action == "restart_profile":
                profile_id = _require_named_profile(normalized, "profile_id")
                _require_known_profile(root, profile_id)
                if profile_id == "bot_admin":
                    raise ControlPlaneError("bot_admin gateway restart_profile is not allowed")
                try:
                    argv_for(operation, normalized, hermes_bin="hermes")
                except OfficialOpError as exc:
                    raise ControlPlaneError(str(exc)) from None
                return normalized
            if action == "restart_service":
                unit = normalized.get("unit") or DEFAULT_RESTART_UNIT
                if not isinstance(unit, str) or unit not in ALLOWED_RESTART_UNITS:
                    raise ControlPlaneError("restart unit is not on the allowlist")
                reason = normalized.get("reason")
                if reason is not None and (
                    not isinstance(reason, str) or not reason.strip() or len(reason) > 500
                ):
                    raise ControlPlaneError("restart reason is invalid")
                normalized["unit"] = unit
                if isinstance(reason, str):
                    normalized["reason"] = reason.strip()
                return normalized
            raise ControlPlaneError(f"unsupported gateway action: {action or 'missing'}")

        if operation in REGISTRY_OPERATIONS:
            return normalized

        raise ControlPlaneError(f"operation is not allowlisted: {operation}")

    def request_status(self, request_id: Any = None, plan_id: Any = None) -> dict[str, Any]:
        """Return the privileged-applier result for a queued request."""
        stem: str | None = None
        if isinstance(request_id, str) and REQUEST_ID_RE.fullmatch(request_id.strip()):
            stem = request_id.strip()
        elif isinstance(plan_id, str) and _PLAN_PATTERN.fullmatch(plan_id):
            with sqlite3.connect(self._audit_db) as conn:
                row = conn.execute(
                    "SELECT output FROM control_plane_audit "
                    "WHERE plan_id = ? AND status = 'queued' ORDER BY id DESC LIMIT 1",
                    (plan_id,),
                ).fetchone()
            if row and isinstance(row[0], str) and REQUEST_ID_RE.fullmatch(row[0]):
                stem = row[0]
        if stem is None:
            raise ControlPlaneError("a valid request_id or plan_id is required")
        result_path = self._registry_spool / f"{stem}.result.json"
        request_path = self._registry_spool / f"{stem}.json"
        if result_path.is_file():
            try:
                payload = json.loads(result_path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise ControlPlaneError(f"result is unreadable: {type(exc).__name__}") from None
            if not isinstance(payload, Mapping):
                raise ControlPlaneError("result is invalid")
            return {
                "success": True,
                "request_id": stem,
                "status": payload.get("status", "unknown"),
                "result": dict(payload),
            }
        if request_path.is_file():
            return {"success": True, "request_id": stem, "status": "queued", "result": None}
        raise ControlPlaneError("request is unknown")

    def _persist_audit(
        self,
        *,
        plan_id: str,
        operation: str,
        candidate_hash: str,
        approval_id: str,
        status: str,
        official: dict[str, Any] | None,
        error: str | None,
        verification: dict[str, Any],
        approval_info: dict[str, Any] | None = None,
    ) -> None:
        argv = json.dumps(official.get("argv")) if official else None
        output = official.get("output") if official else None
        approver = approval_info.get("approver") if approval_info else None
        with sqlite3.connect(self._audit_db) as conn:
            conn.execute(
                """
                INSERT INTO control_plane_audit (
                    plan_id, operation, candidate_hash, approval_id,
                    status, argv, output, error, verified, verification_reason,
                    approver
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan_id,
                    operation,
                    candidate_hash,
                    approval_id,
                    status,
                    argv,
                    output,
                    error,
                    int(bool(verification.get("verified"))),
                    verification.get("reason") or verification.get("method") or "",
                    approver or "",
                ),
            )


def _audit_db_path(audit_db: Path | str | None) -> Path:
    if audit_db is not None:
        raw = str(audit_db)
    else:
        raw = os.getenv("CONTROL_PLANE_AUDIT_DB", "")
    if raw:
        path = Path(os.path.expandvars(raw)).expanduser().resolve()
    else:
        path = Path("/var/lib/hermes-secretary/control-plane/audit.db").resolve()
    if "\x00" in str(path):
        raise ControlPlaneError("audit database path contains a NUL byte")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _init_audit_db(path: Path) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS control_plane_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                plan_id TEXT NOT NULL,
                operation TEXT NOT NULL,
                candidate_hash TEXT NOT NULL,
                approval_id TEXT NOT NULL,
                status TEXT NOT NULL,
                argv TEXT,
                output TEXT,
                error TEXT,
                verified INTEGER NOT NULL DEFAULT 0,
                verification_reason TEXT NOT NULL DEFAULT "",
                approver TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_audit_plan ON control_plane_audit(plan_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_audit_created ON control_plane_audit(created_at DESC)"
        )
        # Backward-compatible migration for audit dbs created before the approver column.
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(control_plane_audit)")
        }
        if "approver" not in columns:
            conn.execute("ALTER TABLE control_plane_audit ADD COLUMN approver TEXT")


def _is_service_restart(operation: str, candidate: Mapping[str, Any]) -> bool:
    return operation == "gateway" and str(candidate.get("action") or "").strip().lower() == "restart_service"


def _policy_profiles(root: Path) -> set[str]:
    path = root / "policy" / "profiles.yml"
    if not path.is_file():
        raise ControlPlaneError("policy/profiles.yml is missing")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        raise ControlPlaneError(f"policy/profiles.yml is unreadable: {type(exc).__name__}") from None
    profiles = data.get("profiles")
    if not isinstance(profiles, Mapping):
        raise ControlPlaneError("policy/profiles.yml has no profiles map")
    return {str(name) for name in profiles}


def _plugin_allowlist(root: Path) -> dict[str, dict[str, str]]:
    path = root / "policy" / "plugins.yml"
    if not path.is_file():
        raise ControlPlaneError("plugin allowlist is missing")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        raise ControlPlaneError(f"plugin allowlist is unreadable: {type(exc).__name__}") from None
    plugins = data.get("plugins")
    if not isinstance(plugins, Mapping):
        raise ControlPlaneError("plugin allowlist has no plugins map")
    out: dict[str, dict[str, str]] = {}
    for name, row in plugins.items():
        if not isinstance(name, str) or not isinstance(row, Mapping):
            continue
        identifier = row.get("identifier")
        ref = row.get("ref")
        if isinstance(identifier, str) and isinstance(ref, str):
            out[name] = {"identifier": identifier, "ref": ref}
    return out


def _bot_desktop_profiles(root: Path) -> set[str]:
    path = root / "config" / "bot_desktop.yml"
    if not path.is_file():
        return set()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return set()
    enabled = data.get("enabled_profiles") or []
    if not isinstance(enabled, list):
        return set()
    return {str(item) for item in enabled if isinstance(item, str)}


def _require_named_profile(candidate: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = candidate.get(key)
        if isinstance(value, str) and PROFILE_ID_RE.fullmatch(value):
            if value == "default":
                raise ControlPlaneError("the default (host) profile is not addressable here")
            return value
    raise ControlPlaneError("a valid profile_id or bot_id is required")


def _require_known_profile(root: Path, profile_id: str) -> None:
    if profile_id not in _policy_profiles(root):
        raise ControlPlaneError(f"profile {profile_id!r} is not listed in policy/profiles.yml")


def candidate_digest(operation: str, candidate: Mapping[str, Any]) -> str:
    """SHA-256 hex digest that plan ids and approval tokens are bound to."""
    canonical = _canonical_json({"operation": operation, "candidate": _validate_candidate(candidate)})
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ControlPlaneError("candidate must contain JSON values only") from exc


def _validate_candidate(candidate: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(candidate, Mapping):
        raise ControlPlaneError("candidate must be an object")
    value = deepcopy(dict(candidate))
    _walk_validate(value)
    return value


def _walk_validate(value: Any) -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ControlPlaneError("candidate keys must be strings")
            normalized = key.casefold().replace("-", "_").replace(".", "_")
            if normalized in _FORBIDDEN_KEYS:
                raise ControlPlaneError(f"candidate field {key!r} is not allowed")
            if normalized in _SECRET_VALUE_KEYS:
                raise ControlPlaneError(f"candidate field {key!r} may not contain a secret")
            _walk_validate(child)
    elif isinstance(value, list):
        for child in value:
            _walk_validate(child)
    elif value is not None and not isinstance(value, (str, int, float, bool)):
        raise ControlPlaneError("candidate must contain JSON values only")


def _audit_approval_id(approval_id: str) -> str:
    """Return a non-secret audit identifier for an approval id.

    Signed bearer tokens must not be written to the audit database; a hash
    preserves correlation without leaking a reusable credential.
    """
    return f"sha256:{hashlib.sha256(approval_id.encode('utf-8')).hexdigest()}"
