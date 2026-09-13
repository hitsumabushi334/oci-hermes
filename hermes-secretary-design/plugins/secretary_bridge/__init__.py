from __future__ import annotations

"""Expose policy-checked Hermes Bot Chat delivery as a Hermes tool."""

from collections.abc import Mapping
from typing import Any, Callable

from runtime.caller import CallerResolutionError, CallerResolver, resolve_caller_profile
from runtime.router import RouterError, SpecialistMessenger
from tools.registry import tool_error, tool_result

MESSAGE_SPECIALIST_SCHEMA = {
    "name": "message_specialist",
    "description": (
        "Send a message to an explicitly policy-approved Hermes specialist Bot Chat. "
        "The target and caller are checked against the profile policy. "
        "classification is the message classification; omitted values are treated as CONFIDENTIAL."
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "required": ["target", "message"],
        "properties": {
            "target": {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,47}$"},
            "message": {"type": "string", "minLength": 1, "maxLength": 32768},
            "conversation_hint": {"type": "string", "minLength": 1, "maxLength": 200},
            "classification": {
                "type": "string",
                "enum": ["PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"],
            },
        },
    },
}

_RESOLVER: CallerResolver | None = None


def set_caller_resolver(resolver: CallerResolver | None) -> None:
    """Test hook: inject a Hermes-dispatch caller resolver."""
    global _RESOLVER
    _RESOLVER = resolver


def _denied(message: str, audit: Mapping[str, Any] | None = None) -> str:
    payload = {"error": str(message), "success": False, "status": "denied"}
    if audit:
        payload["audit"] = dict(audit)
    return tool_error(str(message), success=False, status="denied", audit=payload.get("audit"))


def _handle_message_specialist(args: dict[str, Any], **kwargs: Any) -> str:
    audit = {
        "caller": "",
        "target": args.get("target") if isinstance(args.get("target"), str) else "",
        "classification": args.get("classification") if "classification" in args else "CONFIDENTIAL",
        "transport": "hermes-cli",
        "session_title": "Bot Chat",
        "decision": "deny",
    }
    try:
        if "url" in args or "base_url" in args:
            audit["reason"] = "URL/base_url transport arguments are not allowed"
            return _denied(audit["reason"], audit)
        caller = resolve_caller_profile(kwargs, resolver=_RESOLVER)
        audit["caller"] = caller
        messenger = SpecialistMessenger.from_environment(caller_profile_id=caller)
        send_kwargs: dict[str, Any] = {
            "target": args.get("target"),
            "message": args.get("message"),
            "conversation_hint": args.get("conversation_hint"),
        }
        if "classification" in args:
            send_kwargs["classification"] = args.get("classification")
        result = messenger.send(**send_kwargs)
        if not result.get("success"):
            error = result.get("error") or {}
            message = error.get("message") if isinstance(error, Mapping) else str(error)
            return _denied(
                message or result.get("status") or "specialist delivery failed",
                result.get("audit") or audit,
            )
        return tool_result(result)
    except CallerResolutionError as exc:
        audit["reason"] = str(exc)
        return _denied(str(exc), audit)
    except RouterError as exc:
        audit.update(getattr(exc, "audit", {}) or {})
        audit["reason"] = str(exc)
        audit["decision"] = "deny"
        return _denied(str(exc), audit)
    except Exception:
        audit["reason"] = "specialist message failed: unexpected error"
        return _denied(audit["reason"], audit)


def register(ctx) -> None:
    ctx.register_tool(
        name="message_specialist",
        toolset="secretary_bridge",
        schema=MESSAGE_SPECIALIST_SCHEMA,
        handler=_handle_message_specialist,
        emoji="↗",
    )
