from __future__ import annotations

"""Expose the repository's existing CalendarToolset to Hermes.

This plugin deliberately contains no calendar business logic. It injects a
stable owner namespace and delegates every operation to CalendarToolset, which
in turn coordinates CalendarService, the provider, and SQLite references.
"""

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from tools.registry import tool_error, tool_result

from runtime.calendar_events import READ_TOOLS, write_event

_COMMON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
}


SCHEMAS: dict[str, dict[str, Any]] = {
    "calendar_list_events": {
        **_COMMON_SCHEMA,
        "description": "List bounded calendar candidates. Resolve ambiguous targets before mutation.",
        "properties": {
            "query": {"type": ["string", "null"]},
            "calendar_id": {"type": ["string", "null"]},
            "page_size": {"type": "integer", "minimum": 1, "maximum": 100},
            "page_token": {"type": ["string", "null"]},
        },
    },
    "calendar_get_event": {
        **_COMMON_SCHEMA,
        "description": "Get one latest calendar event by reference or external id.",
        "oneOf": [{"required": ["reference_id"]}, {"required": ["external_event_id"]}],
        "properties": {
            "reference_id": {"type": ["string", "null"]},
            "external_event_id": {"type": ["string", "null"]},
        },
    },
    "calendar_resolve_reference": {
        **_COMMON_SCHEMA,
        "description": "Resolve a recent or explicitly identified calendar reference without guessing.",
        "required": ["relation", "operation_type"],
        "properties": {
            "relation": {
                "type": "string",
                "enum": ["recent", "latest", "last"],
                "default": "recent",
            },
            "operation_type": {
                "type": "string",
                "enum": ["create", "update", "delete", "read", "list"],
            },
            "reference_id": {"type": ["string", "null"], "minLength": 1},
        },
    },
    "calendar_create_event": {
        **_COMMON_SCHEMA,
        "description": "Create a calendar event and its searchable reference at the service boundary.",
        "required": ["calendar_id", "summary", "start_at", "end_at", "timezone"],
        "properties": {
            "source_profile_id": {"const": "calendar"},
            "calendar_id": {"type": "string", "minLength": 1},
            "summary": {"type": "string", "minLength": 1},
            "start_at": {"type": "string", "format": "date-time"},
            "end_at": {"type": "string", "format": "date-time"},
            "timezone": {"type": "string", "minLength": 1},
            "recurring_parent_id": {"type": ["string", "null"]},
            "has_future_occurrences": {"type": "boolean"},
            "is_all_day": {"type": "boolean"},
            "operation_id": {"type": ["string", "null"]},
        },
    },
    "calendar_update_event": {
        **_COMMON_SCHEMA,
        "description": "Refresh the latest event and update it with its searchable reference.",
        "required": ["reference_id", "patch"],
        "properties": {
            "reference_id": {"type": "string", "minLength": 1},
            "patch": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "summary": {"type": ["string", "null"]},
                    "start_at": {"type": ["string", "null"], "format": "date-time"},
                    "end_at": {"type": ["string", "null"], "format": "date-time"},
                    "timezone": {"type": ["string", "null"]},
                    "is_all_day": {"type": ["boolean", "null"]},
                },
            },
            "operation_id": {"type": ["string", "null"]},
        },
    },
    "calendar_delete_event": {
        **_COMMON_SCHEMA,
        "description": (
            "Delete the latest event and remove its searchable reference. This can delete events the user "
            "entered by hand. Before calling, state the event's name, date and time and get the user's confirmation."
        ),
        "required": ["reference_id"],
        "properties": {
            "reference_id": {"type": "string", "minLength": 1},
            "operation_id": {"type": ["string", "null"]},
        },
    },
}


def _owner_id(kwargs: dict[str, Any]) -> str:
    configured = os.getenv("CALENDAR_OWNER_ID")
    if configured and configured.strip():
        return configured.strip()
    session_id = kwargs.get("session_id")
    if isinstance(session_id, str) and session_id.strip():
        return f"hermes-session:{session_id.strip()}"
    guild_id = os.getenv("DISCORD_GUILD_ID", "default")
    return f"discord-guild:{guild_id}"


@lru_cache(maxsize=1)
def _toolset():
    try:
        from calendar_adapter.fake import FakeCalendarProvider
        from calendar_adapter.google import GoogleCalendarProvider
        from calendar_tool.service import CalendarService
        from calendar_tool.toolset import CalendarToolset
        from shared_reference.repository import ReferenceRepository
    except ImportError as exc:  # pragma: no cover - deployment wiring failure
        raise RuntimeError("Calendar-agent packages are not on PYTHONPATH") from exc

    provider_name = os.getenv("CALENDAR_PROVIDER", "google").strip().lower()
    if provider_name == "fake":
        fixture = os.getenv("CALENDAR_FAKE_FIXTURE_PATH")
        if fixture:
            owner = os.getenv("CALENDAR_OWNER_ID", "").strip()
            if not owner:
                raise ValueError("CALENDAR_OWNER_ID is required for a fake Calendar fixture")
            provider = FakeCalendarProvider.from_fixture(
                Path(fixture), owner_user_id=owner,
                calendar_id=os.getenv("GOOGLE_CALENDAR_ID", "primary"),
            )
        else:
            provider = FakeCalendarProvider()
    elif provider_name == "google":
        provider = GoogleCalendarProvider(read_only=_read_only())
    else:
        raise RuntimeError("CALENDAR_PROVIDER must be google or fake")

    database = os.getenv("CALENDAR_REFERENCE_DB")
    if not database:
        database = "/var/lib/hermes-secretary/calendar/references.db"
    database_path = Path(database)
    if database != ":memory:":
        database_path.parent.mkdir(parents=True, exist_ok=True)
    return CalendarToolset(
        CalendarService(
            provider=provider,
            references=ReferenceRepository(database),
        )
    )


def _handle(name: str, args: dict[str, Any], **kwargs: Any) -> str:
    try:
        if _read_only() and name not in READ_TOOLS:
            return tool_error("Calendar is read-only.")
        arguments = dict(args or {})
        arguments.pop("owner_user_id", None)
        arguments["owner_user_id"] = _owner_id(kwargs)
        result = _toolset().invoke(name, arguments)
        try:
            write_event(name, result)
        except OSError as exc:
            logging.getLogger(__name__).warning("calendar_event_ipc_failed error=%s", type(exc).__name__)
        return tool_result(result)
    except (ValueError, TypeError) as exc:
        return tool_error(str(exc))
    except Exception as exc:  # noqa: BLE001 - plugin boundary
        return tool_error(f"calendar tool failed: {type(exc).__name__}")


def _read_only() -> bool:
    return os.getenv("CALENDAR_READ_ONLY") == "1" or os.getenv("HERMES_INTERVIEW_DEMO") == "1"


def register(ctx) -> None:
    for name, schema in SCHEMAS.items():
        if _read_only() and name not in READ_TOOLS:
            continue
        ctx.register_tool(
            name=name,
            toolset="secretary_calendar",
            schema={
                "description": schema["description"],
                "parameters": {key: value for key, value in schema.items() if key != "description"},
            },
            handler=lambda args, _name=name, **kwargs: _handle(_name, args, **kwargs),
            emoji="📅",
        )
