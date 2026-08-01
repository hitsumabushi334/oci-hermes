from __future__ import annotations

import sys
from datetime import UTC
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from calendar_adapter.google import parse_google_event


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
