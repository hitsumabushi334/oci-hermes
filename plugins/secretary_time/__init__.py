"""Hermes plugin exposing the shared current date/time tool to every Profile."""

from __future__ import annotations

from tools.registry import tool_error, tool_result

from .service import CurrentDateTimeService

CURRENT_DATETIME_SCHEMA = {
    "name": "secretary_current_datetime",
    "description": (
        "Return the current date, time, timezone, UTC offset, ISO week, and "
        "weekday from the system clock. Use this before interpreting relative dates."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "timezone": {
                "type": "string",
                "description": "Optional IANA timezone; defaults to HERMES_TIMEZONE or Asia/Tokyo.",
            }
        },
        "additionalProperties": False,
    },
}


def _handle_current_datetime(args: dict, **_kwargs) -> str:
    try:
        timezone_name = args.get("timezone")
        if timezone_name is not None and not isinstance(timezone_name, str):
            return tool_error("timezone must be an IANA timezone string")
        return tool_result(
            CurrentDateTimeService().get(timezone_name=timezone_name)
        )
    except ValueError as exc:
        return tool_error(str(exc))
    except Exception as exc:  # noqa: BLE001 - plugin boundary
        return tool_error(f"current datetime tool failed: {type(exc).__name__}")


def register(ctx) -> None:
    ctx.register_tool(
        name="secretary_current_datetime",
        toolset="secretary_time",
        schema=CURRENT_DATETIME_SCHEMA,
        handler=_handle_current_datetime,
        emoji="🕒",
    )
