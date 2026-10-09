from __future__ import annotations

"""Bounded operations observability tools.

Only sanitized observation and a request to the external supervisor are
exposed.  This plugin intentionally has no subprocess, shell, or systemd
integration.
"""

import json
import os
import re
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from tools.registry import tool_error, tool_result

_COMMON = {"type": "object", "additionalProperties": False}
SCHEMAS: dict[str, dict[str, Any]] = {
    "ops_health": {
        **_COMMON,
        "description": "Read sanitized Hermes service health; unknown is never treated as healthy.",
        "properties": {},
    },
    "ops_metrics": {
        **_COMMON,
        "description": "Read sanitized, bounded operations metrics.",
        "properties": {
            "names": {"type": "array", "items": {"type": "string", "maxLength": 100}, "maxItems": 50},
        },
    },
    "ops_logs": {
        **_COMMON,
        "description": "Read a bounded sanitized log view; raw logs and arbitrary paths are not accepted.",
        "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 100}},
    },
    "ops_runbook": {
        **_COMMON,
        "description": "Describe one pre-defined runbook without executing host commands.",
        "required": ["name"],
        "properties": {
            "name": {"type": "string", "enum": ["gateway_health", "gateway_restart"]},
        },
    },
    "ops_restart_request": {
        **_COMMON,
        "description": "Preview a gateway restart plan; it is never applied here and needs bot_admin approval.",
        "properties": {
            "reason": {"type": "string", "minLength": 1, "maxLength": 500},
            "target": {"type": "string", "const": "gateway"},
            "profile": {"type": "string", "minLength": 1, "maxLength": 64},
        },
    },
    "ops_restart_status": {
        **_COMMON,
        "description": "Poll the privileged-applier status for a queued gateway restart request.",
        "properties": {
            "request_id": {"type": "string", "minLength": 1, "maxLength": 200},
            "plan_id": {"type": "string", "minLength": 1, "maxLength": 200},
        },
    },
}

_REDACTION = re.compile(
    r"(?i)(authorization|cookie|token|secret|password|api[_-]?key)(\s*[:=]\s*)[^\s,;]+"
)
_STATUS_PROVIDER: Callable[[str, dict[str, Any]], Mapping[str, Any]] | None = None


def set_status_provider(provider: Callable[[str, dict[str, Any]], Mapping[str, Any]] | None) -> None:
    """Install an observation provider for the host integration or tests."""
    global _STATUS_PROVIDER
    _STATUS_PROVIDER = provider


def _redact(value: Any) -> Any:
    if isinstance(value, str):
        return _REDACTION.sub(r"\1\2[REDACTED]", value)
    if isinstance(value, Mapping):
        return {str(key): _redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value[:100]]
    return value


def _observe(kind: str, args: dict[str, Any]) -> dict[str, Any]:
    if _STATUS_PROVIDER is not None:
        value = _STATUS_PROVIDER(kind, dict(args))
        if not isinstance(value, Mapping):
            raise ValueError("operations observer returned invalid data")
        return dict(_redact(value))

    if kind == "health":
        configured = os.getenv("OPS_HEALTH_STATUS", "unknown").strip().lower()
        if configured not in {"healthy", "degraded", "unhealthy", "unknown"}:
            configured = "unknown"
        return {"success": configured != "unknown", "status": configured}

    if kind == "metrics":
        raw = os.getenv("OPS_METRICS_JSON", "").strip()
        if not raw:
            return {"success": False, "status": "unknown", "metrics": {}}
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {"success": False, "status": "unknown", "metrics": {}}
        if not isinstance(parsed, Mapping):
            return {"success": False, "status": "unknown", "metrics": {}}
        return {"success": True, "status": "completed", "metrics": _redact(dict(parsed))}

    if kind == "logs":
        raw = os.getenv("OPS_SANITIZED_LOGS_JSON", "").strip()
        if not raw:
            return {"success": False, "status": "unknown", "entries": []}
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {"success": False, "status": "unknown", "entries": []}
        if not isinstance(parsed, list):
            return {"success": False, "status": "unknown", "entries": []}
        limit = args.get("limit", 50)
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise ValueError("limit must be an integer")
        return {"success": True, "status": "completed", "entries": _redact(parsed[: min(limit, 100)])}

    raise ValueError("unknown observation kind")


def _handle_health(args: dict[str, Any], **_: Any) -> str:
    return tool_result(_observe("health", args))


def _handle_metrics(args: dict[str, Any], **_: Any) -> str:
    return tool_result(_observe("metrics", args))


def _handle_logs(args: dict[str, Any], **_: Any) -> str:
    return tool_result(_observe("logs", args))


def _handle_runbook(args: dict[str, Any], **_: Any) -> str:
    name = args.get("name")
    if name not in {"gateway_health", "gateway_restart"}:
        return tool_error("runbook is not allowlisted", status="denied", success=False)
    if name == "gateway_health":
        return tool_result({"success": True, "status": "completed", "runbook": name, "steps": ["ops_health"]})
    return tool_result(
        {
            "success": False,
            "status": "unimplemented_official_op",
            "runbook": name,
            "message": "runbook execution belongs to the external supervisor",
        }
    )


def _handle_restart_request(args: dict[str, Any], **_: Any) -> str:
    if "command" in args or "argv" in args or "path" in args:
        return tool_error("raw restart command is not allowed", status="denied", success=False)
    reason = args.get("reason", "operator requested gateway restart")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        return tool_error("restart reason is invalid", status="denied", success=False)
    target = args.get("target", "gateway")
    if target != "gateway":
        return tool_error("restart target is not allowlisted", status="denied", success=False)
    # Preview only: this tool can never apply. A bot_admin approval and the
    # control-plane apply_gateway tool are required; the privileged applier
    # owns the actual restart. plan_id is deterministic for the candidate, so
    # preview_gateway with the same candidate reproduces it in another process.
    from runtime.control_plane import ControlPlaneError

    candidate: dict[str, Any] = {"action": "restart_service", "reason": reason.strip()}
    profile = args.get("profile")
    if profile is not None:
        candidate = {"action": "restart_profile", "profile_id": profile}
    try:
        result = _get_plane().preview("gateway", candidate)
    except ControlPlaneError as exc:
        return tool_error(str(exc), status="denied", success=False)
    return tool_result(
        {
            "success": True,
            "status": "pending_approval",
            "plan_id": result.get("plan_id"),
            "plan_hash": result.get("candidate_hash"),
            "note": "bot_admin approval required; apply via control-plane apply_gateway",
        }
    )


_PLANE: Any = None


def _get_plane() -> Any:
    global _PLANE
    if _PLANE is None:
        from runtime.control_plane import ControlPlane

        _PLANE = ControlPlane()
    return _PLANE


def set_control_plane(plane: Any) -> None:
    """Install a ControlPlane for the host integration or tests."""
    global _PLANE
    _PLANE = plane


def _handle_restart_status(args: dict[str, Any], **_: Any) -> str:
    from runtime.control_plane import ControlPlaneError

    try:
        plane = _get_plane()
        result = plane.request_status(
            request_id=args.get("request_id"),
            plan_id=args.get("plan_id"),
        )
    except ControlPlaneError as exc:
        return tool_error(str(exc), status="denied", success=False)
    return tool_result(result)


def _handle(name: str, args: dict[str, Any], **kwargs: Any) -> str:
    try:
        arguments = dict(args or {})
        if {"command", "argv", "shell", "path"} & set(arguments):
            return tool_error("raw operations input is not allowed", status="denied", success=False)
        if name == "ops_health":
            return _handle_health(arguments, **kwargs)
        if name == "ops_metrics":
            return _handle_metrics(arguments, **kwargs)
        if name == "ops_logs":
            return _handle_logs(arguments, **kwargs)
        if name == "ops_runbook":
            return _handle_runbook(arguments, **kwargs)
        if name == "ops_restart_request":
            return _handle_restart_request(arguments, **kwargs)
        if name == "ops_restart_status":
            return _handle_restart_status(arguments, **kwargs)
        return tool_error("unknown operations operation", status="denied", success=False)
    except (OSError, ValueError, TypeError) as exc:
        return tool_error(str(exc), status="denied", success=False)
    except Exception as exc:  # noqa: BLE001 - plugin boundary
        return tool_error(f"operations tool failed: {type(exc).__name__}", status="denied", success=False)


def register(ctx) -> None:
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name,
            toolset="secretary_ops",
            schema=schema,
            handler=lambda args, _name=name, **kwargs: _handle(_name, args, **kwargs),
        )
