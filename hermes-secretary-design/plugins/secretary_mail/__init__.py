from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

from tools.registry import tool_error, tool_result

from runtime.caller import CallerResolutionError, CallerResolver, resolve_caller_profile

_REPO_ROOT = Path(__file__).resolve().parents[3]
_MAIL_ROOT = _REPO_ROOT / "tools" / "Mail-agent"
if _MAIL_ROOT.is_dir() and str(_MAIL_ROOT) not in sys.path:
    sys.path.insert(0, str(_MAIL_ROOT))

_COMMON_SCHEMA = {"type": "object", "additionalProperties": False}
SCHEMAS: dict[str, dict[str, Any]] = {
    "mail_list_recent": {
        **_COMMON_SCHEMA,
        "description": "List bounded recent Gmail identities without message bodies.",
        "properties": {
            "query": {"type": ["string", "null"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        },
    },
    "mail_get": {
        **_COMMON_SCHEMA,
        "description": "Get one current Gmail identity snapshot, never the full body.",
        "oneOf": [
            {"required": ["reference_id"]},
            {"required": ["external_resource_id"]},
        ],
        "properties": {
            "reference_id": {"type": ["string", "null"]},
            "external_resource_id": {"type": ["string", "null"]},
        },
    },
    "mail_draft_create": {
        **_COMMON_SCHEMA,
        "description": "Create a Gmail draft while retaining only typed identity locally.",
        "required": ["to", "subject", "body"],
        "properties": {
            "to": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "cc": {"type": "array", "items": {"type": "string"}},
            "bcc": {"type": "array", "items": {"type": "string"}},
            "subject": {"type": "string", "minLength": 1},
            "body": {"type": "string"},
            "classification": {"type": "string"},
            "operation_id": {"type": ["string", "null"]},
        },
    },
    "mail_send": {
        **_COMMON_SCHEMA,
        "description": "Send only after explicit approval and external truth reconciliation.",
        "required": ["reference_id"],
        "properties": {
            "reference_id": {"type": "string", "minLength": 1},
            "operation_id": {"type": ["string", "null"]},
            "approved": {"type": "boolean"},
        },
    },
    "mail_delete": {
        **_COMMON_SCHEMA,
        "description": "Mail deletion is disabled by policy and always fails closed.",
        "required": ["reference_id"],
        "properties": {"reference_id": {"type": "string", "minLength": 1}},
    },
    "mail_resolve_reference": {
        **_COMMON_SCHEMA,
        "description": "Resolve a bounded mail identity reference without copying its body.",
        "required": ["expression"],
        "properties": {
            "expression": {"type": "string", "minLength": 1},
            "reference_id": {"type": ["string", "null"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 5},
        },
    },
}

_RESOLVER: CallerResolver | None = None


def set_caller_resolver(resolver: CallerResolver | None) -> None:
    global _RESOLVER
    _RESOLVER = resolver


def reset_mail_toolset() -> None:
    _toolset.cache_clear()


@lru_cache(maxsize=1)
def _toolset():
    try:
        from mail_adapter.fake import FakeMailProvider
        from mail_tool.repository import MailRepository
        from mail_tool.service import MailService
        from mail_tool.toolset import MailToolset
    except ImportError as exc:  # pragma: no cover - deployment wiring failure
        raise RuntimeError("Mail-agent packages are not on PYTHONPATH") from exc

    provider_name = os.getenv("MAIL_PROVIDER", "gmail").strip().lower()
    if provider_name == "fake":
        provider = FakeMailProvider()
    elif provider_name == "gmail":
        from mail_adapter.gmail import HermesGmailProvider

        provider = HermesGmailProvider()
        # Probe Hermes connector schemas at toolset build, not on first send.
        provider.available_tools()
    else:
        raise RuntimeError("MAIL_PROVIDER must be fake or gmail")
    database = os.path.expandvars(
        os.getenv("MAIL_REFERENCE_DB")
        or os.getenv("MAIL_DB_PATH")
        or "/var/lib/hermes-secretary/mail/references.db"
    )
    Path(database).parent.mkdir(parents=True, exist_ok=True)
    return MailToolset(
        MailService(provider=provider, references=MailRepository(database))
    )


def _owner_id(kwargs: dict[str, Any]) -> str:
    configured = os.getenv("MAIL_OWNER_ID")
    if configured and configured.strip():
        return configured.strip()
    session_id = kwargs.get("session_id")
    if isinstance(session_id, str) and session_id.strip():
        return f"hermes-session:{session_id.strip()}"
    raise ValueError("mail owner identity is unavailable")


def _handle(name: str, args: dict[str, Any], **kwargs: Any) -> str:
    try:
        caller = resolve_caller_profile(kwargs, resolver=_RESOLVER)
        if caller != "mail":
            return tool_error(
                "mail tools require the mail caller profile",
                success=False,
                status="denied",
            )
        arguments = dict(args or {})
        arguments.pop("owner_user_id", None)
        arguments["owner_user_id"] = _owner_id(kwargs)
        return tool_result(_toolset().invoke(name, arguments))
    except CallerResolutionError as exc:
        return tool_error(str(exc), success=False, status="denied")
    except (ValueError, TypeError) as exc:
        return tool_error(str(exc), success=False, status="denied")
    except Exception as exc:  # noqa: BLE001 - plugin boundary must be fail-closed
        return tool_error(
            f"mail tool failed: {type(exc).__name__}", success=False, status="denied"
        )


def register(ctx) -> None:
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name,
            toolset="secretary_mail",
            schema=schema,
            handler=lambda args, _name=name, **kwargs: _handle(_name, args, **kwargs),
            emoji="✉",
        )
