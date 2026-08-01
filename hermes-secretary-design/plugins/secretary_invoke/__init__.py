from __future__ import annotations

"""Expose the bounded ProfileInvoker as one Hermes tool."""

from typing import Any

from runtime.router import ProfileInvoker, RouterError
from tools.registry import tool_error, tool_result

INVOKE_PROFILE_SCHEMA = {
    "name": "invoke_profile",
    "description": (
        "Invoke an explicitly allowed Hermes Profile for a bounded subtask. "
        "Only the configured target profiles can be selected."
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "required": ["profile_id", "task"],
        "properties": {
            "profile_id": {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,47}$"},
            "task": {"type": "string", "minLength": 1, "maxLength": 32768},
        },
    },
}


def _handle_invoke_profile(args: dict[str, Any], **kwargs: Any) -> str:
    try:
        profile_id = args.get("profile_id")
        task = args.get("task")
        if not isinstance(profile_id, str) or not isinstance(task, str):
            return tool_error("profile_id and task must be strings")
        result = ProfileInvoker.from_environment().invoke(
            profile_id=profile_id,
            task=task,
            session_key=kwargs.get("session_id")
            if isinstance(kwargs.get("session_id"), str)
            else None,
        )
        return tool_result(result)
    except RouterError as exc:
        return tool_error(str(exc))
    except Exception as exc:  # noqa: BLE001 - plugin boundary
        return tool_error(f"profile invocation failed: {type(exc).__name__}")


def register(ctx) -> None:
    ctx.register_tool(
        name="invoke_profile",
        toolset="secretary_invoke",
        schema=INVOKE_PROFILE_SCHEMA,
        handler=_handle_invoke_profile,
        emoji="🧭",
    )

