from __future__ import annotations

import json
from datetime import datetime
from uuid import uuid4

from .models import EventDraft, EventPatch, ToolResult
from .service import CalendarService

TOOL_NAMES = (
    "calendar_list_events",
    "calendar_get_event",
    "calendar_resolve_reference",
    "calendar_create_event",
    "calendar_update_event",
    "calendar_delete_event",
)


def _datetime(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


def _jsonable(result: ToolResult) -> dict[str, object]:
    return json.loads(
        json.dumps(result.to_dict(), default=lambda value: value.isoformat())
    )


class CalendarToolset:
    """Stable agent-facing names over the composite CalendarService."""

    def __init__(self, service: CalendarService) -> None:
        self.service = service

    def invoke(self, name: str, arguments: dict[str, object]) -> dict[str, object]:
        if name not in TOOL_NAMES:
            raise ValueError(f"unknown calendar tool: {name}")
        if name == "calendar_list_events":
            result = self.service.list_events(
                owner_user_id=str(arguments["owner_user_id"]),
                query=str(arguments["query"])
                if arguments.get("query") is not None
                else None,
                calendar_id=str(arguments["calendar_id"])
                if arguments.get("calendar_id") is not None
                else None,
                page_size=int(arguments.get("page_size", 50)),
                page_token=str(arguments["page_token"])
                if arguments.get("page_token") is not None
                else None,
            )
        elif name == "calendar_get_event":
            result = self.service.get_event(
                owner_user_id=str(arguments["owner_user_id"]),
                reference_id=str(arguments["reference_id"])
                if arguments.get("reference_id")
                else None,
                external_event_id=str(arguments["external_event_id"])
                if arguments.get("external_event_id")
                else None,
            )
        elif name == "calendar_resolve_reference":
            result = self.service.resolve_reference(
                owner_user_id=str(arguments["owner_user_id"]),
                relation=str(arguments.get("relation", "recent")),
                operation_type=str(arguments["operation_type"])
                if arguments.get("operation_type") is not None
                else None,
                reference_id=str(arguments["reference_id"])
                if arguments.get("reference_id")
                else None,
                query=str(arguments["query"])
                if arguments.get("query") is not None
                else None,
                calendar_id=str(arguments["calendar_id"])
                if arguments.get("calendar_id") is not None
                else None,
                page_size=int(arguments.get("page_size", 5)),
            )
        elif name == "calendar_create_event":
            draft = EventDraft(
                owner_user_id=str(arguments["owner_user_id"]),
                source_profile_id=str(arguments.get("source_profile_id", "calendar")),
                calendar_id=str(arguments["calendar_id"]),
                summary=str(arguments["summary"]),
                start_at=datetime.fromisoformat(str(arguments["start_at"])),
                end_at=datetime.fromisoformat(str(arguments["end_at"])),
                timezone=str(arguments["timezone"]),
                recurring_parent_id=str(arguments["recurring_parent_id"])
                if arguments.get("recurring_parent_id")
                else None,
                has_future_occurrences=bool(
                    arguments.get("has_future_occurrences", False)
                ),
                is_all_day=bool(arguments.get("is_all_day", False)),
            )
            result = self.service.create_event(
                draft, operation_id=str(arguments.get("operation_id") or uuid4())
            )
        elif name == "calendar_update_event":
            raw_patch = arguments.get("patch")
            if not isinstance(raw_patch, dict):
                raise ValueError("patch must be an object")
            patch = EventPatch(
                summary=str(raw_patch["summary"])
                if raw_patch.get("summary") is not None
                else None,
                start_at=_datetime(str(raw_patch["start_at"]))
                if raw_patch.get("start_at") is not None
                else None,
                end_at=_datetime(str(raw_patch["end_at"]))
                if raw_patch.get("end_at") is not None
                else None,
                timezone=str(raw_patch["timezone"])
                if raw_patch.get("timezone") is not None
                else None,
                is_all_day=bool(raw_patch["is_all_day"])
                if raw_patch.get("is_all_day") is not None
                else None,
            )
            result = self.service.update_event(
                owner_user_id=str(arguments["owner_user_id"]),
                reference_id=str(arguments["reference_id"]),
                patch=patch,
                operation_id=str(arguments.get("operation_id") or uuid4()),
            )
        else:
            result = self.service.delete_event(
                owner_user_id=str(arguments["owner_user_id"]),
                reference_id=str(arguments["reference_id"]),
                operation_id=str(arguments.get("operation_id") or uuid4()),
            )
        return _jsonable(result)
