from __future__ import annotations

"""Typed, approval-gated planning tools for Hermes configuration.

The plugin never exposes a shell or arbitrary Hermes command. Preview and apply
are available only to the bot_admin caller resolved from Hermes dispatch
context. Apply requires an explicit approval id and then runs OfficialHermesOps.
"""

from typing import Any

from tools.registry import tool_error, tool_result

from runtime.caller import CallerResolutionError, CallerResolver, resolve_caller_profile
from runtime.control_plane import ControlPlane, ControlPlaneError

_COMMON = {"type": "object", "additionalProperties": False}
_ID = {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,47}$"}

_PREVIEW_FIELDS: dict[str, dict[str, Any]] = {
    "bot": {
        "bot_id": _ID,
        "profile_id": _ID,
        "display_name": {"type": "string", "minLength": 1, "maxLength": 200},
        "role": {"type": "string", "minLength": 1, "maxLength": 64},
        "enabled": {"type": "boolean"},
        "action": {"type": "string", "enum": ["create", "enable", "disable", "delete"], "default": "create"},
    },
    "profile": {
        "profile_id": _ID,
        "display_name": {"type": "string", "minLength": 1, "maxLength": 200},
        "purpose": {"type": "string", "minLength": 1, "maxLength": 1000},
        "toolset_policy": {"type": "string", "minLength": 1, "maxLength": 100},
        "requested_capabilities": {"type": "array", "items": {"type": "string", "maxLength": 100}, "maxItems": 100},
        "secret_references": {"type": "array", "items": {"type": "string", "maxLength": 200}, "maxItems": 50},
        "clone_credentials_from": {"type": ["null"]},
        "enabled": {"type": "boolean"},
        "action": {
            "type": "string",
            "enum": ["create", "enable", "disable", "delete", "update"],
            "default": "create",
        },
        "key": {"type": "string", "maxLength": 100},
        "value": {"type": ["string", "integer"]},
    },
    "tool": {
        "profile_id": _ID,
        "plugin": {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,63}$"},
        "action": {"type": "string", "enum": ["install", "enable", "disable", "remove"]},
        "identifier": {"type": "string", "maxLength": 500},
        "ref": {"type": "string", "pattern": "^[0-9a-f]{40}$"},
        "allow_python_deps": {"type": "boolean"},
    },
    "gateway": {
        "action": {"type": "string", "enum": ["restart_profile", "restart_service"]},
        "profile_id": _ID,
        "unit": {"type": "string", "maxLength": 100},
        "reason": {"type": "string", "minLength": 1, "maxLength": 500},
    },
    "screen": {
        "profile_id": _ID,
        "action": {"type": "string", "enum": ["status", "start", "stop"], "default": "status"},
    },
    "model": {
        "profile_id": _ID,
        "provider": {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,47}$"},
        "model": {"type": "string", "minLength": 1, "maxLength": 200},
        "alias": {"type": "string", "minLength": 1, "maxLength": 200},
        "action": {"type": "string", "enum": ["select", "set_default", "clear"]},
    },
    "cron": {
        "name": {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,127}$"},
        "schedule": {"type": "string", "minLength": 1, "maxLength": 200},
        "target_profile": _ID,
        "task": {"type": "string", "minLength": 1, "maxLength": 4000},
        "delivery_channel_id": {"type": "string", "minLength": 1, "maxLength": 200},
        "classification_ceiling": {"type": "string", "enum": ["PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"]},
        "action": {"type": "string", "enum": ["create", "update", "pause", "resume", "remove"]},
        "enabled": {"type": "boolean"},
    },
    # oci-hermes policy registry: applied by the privileged registry applier.
    "registry": {
        "action": {"type": "string", "enum": ["register", "unregister", "router_add", "router_remove"]},
        "profile_id": _ID,
        "display_name": {"type": "string", "minLength": 1, "maxLength": 200},
        "purpose": {"type": "string", "minLength": 1, "maxLength": 1000},
        "role": {"type": "string", "enum": ["specialist", "orchestrator"]},
        "classification_ceiling": {"type": "string", "enum": ["PUBLIC", "INTERNAL", "CONFIDENTIAL"]},
        "allowed_capabilities": {"type": "array", "items": {"type": "string", "maxLength": 100}, "maxItems": 50},
        "allowed_initiators": {"type": "array", "items": _ID, "maxItems": 50},
        "toolsets": {"type": "array", "items": {"type": "string", "maxLength": 100}, "maxItems": 50},
        "router_description": {"type": "string", "minLength": 1, "maxLength": 200},
    },
    "discord_channel": {
        "action": {"type": "string", "enum": ["create", "bind", "unbind"]},
        "name": {"type": "string", "pattern": "^[a-z0-9][a-z0-9-]{0,99}$"},
        "profile_id": _ID,
        "channel_id": {"type": "string", "pattern": "^[0-9]{1,30}$"},
        "archive": {"type": "boolean", "default": True},
    },
}


def _preview_schema(operation: str) -> dict[str, Any]:
    return {
        **_COMMON,
        "description": f"Preview a typed Hermes {operation} configuration candidate without changing runtime state.",
        "required": sorted(_required_fields(operation)),
        "properties": dict(_PREVIEW_FIELDS[operation]),
    }


def _required_fields(operation: str) -> set[str]:
    if operation == "bot":
        return {"bot_id"}
    if operation in {"profile", "tool", "model", "screen"}:
        return {"profile_id"}
    if operation == "gateway":
        return {"action"}
    if operation == "registry":
        return {"profile_id", "action"}
    return {"name", "action"}


def _apply_schema(operation: str) -> dict[str, Any]:
    return {
        **_COMMON,
        "description": f"Apply a previewed Hermes {operation} plan after explicit approval.",
        "required": ["plan_id", "approval_id"],
        "properties": {
            "plan_id": {"type": "string", "pattern": "^plan_[a-f0-9]{32}$"},
            "approval_id": {"type": "string", "minLength": 1, "maxLength": 2000},
        },
    }
SCHEMAS: dict[str, dict[str, Any]] = {
    **{f"preview_{operation}": _preview_schema(operation) for operation in _PREVIEW_FIELDS},
    **{f"apply_{operation}": _apply_schema(operation) for operation in _PREVIEW_FIELDS},
}

_PLANE: ControlPlane | None = None
_RESOLVER: CallerResolver | None = None


def _get_plane() -> ControlPlane:
    """Return the process-local ControlPlane, creating it lazily.

    Lazy creation keeps plugin import safe when CONTROL_PLANE_HERMES_HOME is
    not yet configured; only apply (not preview) will fail closed if the env is
    still missing at runtime.
    """
    global _PLANE
    if _PLANE is None:
        _PLANE = ControlPlane()
    return _PLANE


def set_control_plane(plane: ControlPlane | None) -> None:
    """Test/deployment hook for replacing the process-local planner."""
    global _PLANE
    _PLANE = plane or ControlPlane()


def set_caller_resolver(resolver: CallerResolver | None) -> None:
    """Install a caller resolver for Hermes dispatch or isolated tests."""
    global _RESOLVER
    _RESOLVER = resolver


def _preview(operation: str, args: dict[str, Any]) -> str:
    forbidden = {"approval_id", "plan_id"}
    if forbidden & set(args):
        return tool_error("preview does not accept apply fields", status="denied", success=False)
    allowed = set(_PREVIEW_FIELDS[operation])
    unknown = sorted(set(args) - allowed)
    if unknown:
        return tool_error("unknown preview field", status="denied", success=False)
    missing = sorted(_required_fields(operation) - set(args))
    if missing:
        return tool_error("missing required preview field", status="denied", success=False)
    action_field = _PREVIEW_FIELDS[operation].get("action", {})
    action = args.get("action")
    if action is None and "default" in action_field:
        action = action_field["default"]
    action_enum = action_field.get("enum")
    if action_enum is not None and action not in action_enum:
        return tool_error(
            f"action {action!r} is not supported for {operation}",
            status="denied",
            success=False,
        )
    try:
        result = _get_plane().preview(operation, args)
    except ControlPlaneError as exc:
        return tool_error(str(exc), status="denied", success=False)
    return tool_result(result)


def _apply(operation: str, args: dict[str, Any]) -> str:
    try:
        result = _get_plane().apply(operation, args.get("plan_id"), args.get("approval_id"))
    except ControlPlaneError as exc:
        return tool_error(str(exc), status="denied", success=False)
    return tool_result(result)


def _authorize(kwargs: dict[str, Any]) -> None:
    caller = resolve_caller_profile(kwargs, resolver=_RESOLVER)
    if caller != "bot_admin":
        raise CallerResolutionError("control-plane tools require the bot_admin caller profile")


def _handle(name: str, args: dict[str, Any], **kwargs: Any) -> str:
    try:
        _authorize(kwargs)
        arguments = dict(args or {})
        prefix, operation = name.split("_", 1)
        if prefix == "preview" and operation in _PREVIEW_FIELDS:
            return _preview(operation, arguments)
        if prefix == "apply" and operation in _PREVIEW_FIELDS:
            return _apply(operation, arguments)
        return tool_error("unknown control-plane operation", status="denied", success=False)
    except CallerResolutionError as exc:
        return tool_error(str(exc), status="denied", success=False)
    except (TypeError, ValueError) as exc:
        return tool_error(str(exc), status="denied", success=False)
    except Exception as exc:  # noqa: BLE001 - plugin boundary
        return tool_error(f"control-plane tool failed: {type(exc).__name__}", status="denied", success=False)


def register(ctx) -> None:
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name,
            toolset="secretary_control_plane",
            schema=schema,
            handler=lambda args, _name=name, **kwargs: _handle(_name, args, **kwargs),
        )
