from __future__ import annotations

import sys
from datetime import UTC
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).parents[1]))

from calendar_adapter.google import GoogleCalendarProvider, parse_google_event
from calendar_tool.service import CalendarService
from calendar_tool.toolset import CalendarToolset
from shared_reference.repository import ReferenceRepository


def test_parse_google_event_handles_timed_recurring_event() -> None:
    event = parse_google_event(
        {
            "id": "evt-1",
            "summary": "Planning",
            "recurringEventId": "parent-1",
            "start": {"dateTime": "2026-08-01T10:00:00+09:00", "timeZone": "Asia/Tokyo"},
            "end": {"dateTime": "2026-08-01T11:00:00+09:00", "timeZone": "Asia/Tokyo"},
        },
        owner_user_id="discord:123",
        calendar_id="primary",
    )

    assert event.event_id == "evt-1"
    assert event.recurring_parent_id == "parent-1"
    assert event.start_at.tzinfo is not None
    assert event.start_at.astimezone(UTC).hour == 1
    assert event.has_future_occurrences is True


def test_parse_google_event_handles_all_day_event() -> None:
    event = parse_google_event(
        {
            "id": "evt-2",
            "summary": "Holiday",
            "start": {"date": "2026-08-01"},
            "end": {"date": "2026-08-02"},
        },
        owner_user_id="discord:123",
        calendar_id="primary",
        default_timezone="Asia/Tokyo",
    )

    assert event.is_all_day is True
    assert event.start_at.isoformat() == "2026-08-01T00:00:00+09:00"
    assert event.end_at.isoformat() == "2026-08-02T00:00:00+09:00"


def test_google_event_details_reach_calendar_read_tools() -> None:
    payload = {
        "id": "interview",
        "summary": "面接",
        "start": {"dateTime": "2026-08-01T10:00:00+09:00"},
        "end": {"dateTime": "2026-08-01T11:00:00+09:00"},
        "location": "会議室B",
        "description": "面接先: Example株式会社",
        "attendees": [
            {"email": "interviewer@example.com", "displayName": "山田"},
            {"email": "hr@example.com"},
        ],
    }
    provider = GoogleCalendarProvider(read_only=True)
    request = Mock(side_effect=[{"items": [payload]}, payload])
    provider._request = request
    tools = CalendarToolset(CalendarService(provider=provider, references=ReferenceRepository(":memory:")))

    for name, args in [
        ("calendar_list_events", {}),
        ("calendar_get_event", {"external_event_id": "interview"}),
    ]:
        [item] = tools.invoke(name, {"owner_user_id": "discord:123", **args})["items"]
        assert item["summary"] == "面接"
        assert item["location"] == "会議室B"
        assert item["description"] == "面接先: Example株式会社"
        assert item["attendees"] == [
            {"email": "interviewer@example.com", "display_name": "山田"},
            {"email": "hr@example.com", "display_name": None},
        ]
    assert [call.args[0] for call in request.call_args_list] == ["GET", "GET"]
