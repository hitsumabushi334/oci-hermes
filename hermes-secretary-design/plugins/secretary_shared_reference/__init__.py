from __future__ import annotations

import importlib.util
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from tools.registry import tool_error, tool_result

from runtime.caller import CallerResolutionError, CallerResolver, resolve_caller_profile

_SERVICE_PATH = Path(__file__).with_name("service.py")
try:
    if __package__:
        from .service import SharedReferenceService, validate_database_path
    else:
        raise ImportError
except ImportError:
    _spec = importlib.util.spec_from_file_location(
        "secretary_shared_reference_service", _SERVICE_PATH
    )
    if _spec is None or _spec.loader is None:  # pragma: no cover
        raise ImportError("shared reference service is unavailable")
    _service_module = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_service_module)
    SharedReferenceService = _service_module.SharedReferenceService
    validate_database_path = _service_module.validate_database_path


SCHEMAS: dict[str, dict[str, Any]] = {
    "shared_reference_create": {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "resource_type",
            "source_profile_id",
            "external_resource_id",
            "display_label",
        ],
        "properties": {
            "reference_id": {"type": ["string", "null"]},
            "resource_type": {"type": "string"},
            "source_profile_id": {"type": "string"},
            "source_channel_id": {"type": "string"},
            "source_thread_id": {"type": ["string", "null"]},
            "source_session_id": {"type": "string"},
            "source_message_id": {"type": "string"},
            "external_system": {"type": "string"},
            "external_resource_id": {"type": "string", "minLength": 1},
            "display_label": {"type": "string", "minLength": 1},
            "last_operation_at": {"type": ["string", "null"], "format": "date-time"},
            "last_operation_type": {"type": "string"},
            "state": {"type": "string"},
            "classification": {"type": "string"},
            "registered_at": {"type": ["string", "null"], "format": "date-time"},
            "created_at": {"type": ["string", "null"], "format": "date-time"},
            "updated_at": {"type": ["string", "null"], "format": "date-time"},
            "detail": {"type": "object"},
            "metadata": {"type": "object"},
        },
    },
    "shared_reference_resolve": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "expression": {"type": "string", "minLength": 1},
            "resource_types": {"type": "array", "items": {"type": "string"}},
            "source_channel_id": {"type": ["string", "null"]},
            "source_thread_id": {"type": ["string", "null"]},
            "now": {"type": ["string", "null"], "format": "date-time"},
        },
    },
    "shared_reference_revoke": {
        "type": "object",
        "additionalProperties": False,
        "required": ["reference_id"],
        "properties": {"reference_id": {"type": "string", "minLength": 1}},
    },
    "shared_reference_list_recent": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "resource_types": {"type": "array", "items": {"type": "string"}},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        },
    },
}

_RESOLVER: CallerResolver | None = None


def set_caller_resolver(resolver: CallerResolver | None) -> None:
    global _RESOLVER
    _RESOLVER = resolver


def _owner_id(kwargs: dict[str, Any]) -> str:
    """Return the canonical owner identity for shared references.

    Cross-bot references need a stable identity that survives across Hermes
    sessions and profiles.  The operator can set ``SHARED_REFERENCE_OWNER_ID``
    (or a shared ``HERMES_OWNER_ID``) to provide this principal.  When unset we
    fall back to the process-local Hermes dispatch ids; this keeps references
    isolated to one session and is not sufficient for cross-bot sharing.
    """
    configured = os.getenv("SHARED_REFERENCE_OWNER_ID") or os.getenv("HERMES_OWNER_ID")
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    session_id = kwargs.get("session_id")
    if isinstance(session_id, str) and session_id.strip():
        return f"hermes-session:{session_id.strip()}"
    task_id = kwargs.get("task_id")
    if isinstance(task_id, str) and task_id.strip():
        return f"hermes-task:{task_id.strip()}"
    raise ValueError("shared reference owner identity is unavailable")

@lru_cache(maxsize=1)
def _service() -> SharedReferenceService:
    database = os.path.expandvars(
        os.getenv("SHARED_REFERENCE_DB")
        or os.getenv("SHARED_DB_PATH")
        or "/var/lib/hermes-secretary/shared/references.db"
    )
    Path(database).parent.mkdir(parents=True, exist_ok=True)
    return SharedReferenceService(database)


def _handle(name: str, args: dict[str, Any], **kwargs: Any) -> str:
    try:
        caller = resolve_caller_profile(kwargs, resolver=_RESOLVER)
        owner = _owner_id(kwargs)
        arguments = dict(args or {})
        arguments["owner_user_id"] = owner
        if name == "shared_reference_create":
            return tool_result(_service().create(arguments, caller_profile=caller))
        if name == "shared_reference_resolve":
            return tool_result(
                _service().resolve(
                    owner_user_id=owner,
                    expression=arguments.get("expression"),
                    resource_types=arguments.get("resource_types"),
                    source_channel_id=arguments.get("source_channel_id"),
                    source_thread_id=arguments.get("source_thread_id"),
                    now=arguments.get("now"),
                    caller_profile=caller,
                )
            )
        if name == "shared_reference_revoke":
            return tool_result(
                _service().revoke(
                    arguments.get("reference_id"),
                    owner_user_id=owner,
                    caller_profile=caller,
                )
            )
        return tool_result(
            _service().list_recent(
                owner_user_id=owner,
                caller_profile=caller,
                resource_types=arguments.get("resource_types"),
                limit=arguments.get("limit", 20),
            )
        )
    except CallerResolutionError as exc:
        return tool_error(str(exc), success=False, status="denied")
    except (ValueError, TypeError) as exc:
        return tool_error(str(exc), success=False, status="denied")
    except Exception as exc:  # noqa: BLE001 - plugin boundary must fail closed
        return tool_error(
            f"shared reference tool failed: {type(exc).__name__}",
            success=False,
            status="denied",
        )


def register(ctx) -> None:
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name,
            toolset="secretary_reference_read",
            schema=schema,
            handler=lambda args, _name=name, **kwargs: _handle(_name, args, **kwargs),
            emoji="↗",
        )
