from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).parents[3]
AGENT_ROOT = REPO_ROOT / "tools" / "Calendar-agent"
sys.path.insert(0, str(AGENT_ROOT))


def test_list_reads_searchable_reference_and_runs_retention_cleanup() -> None:
    from calendar_adapter.fake import FakeCalendarProvider
    from calendar_tool.service import CalendarService
    from shared_reference.models import EventReference
    from shared_reference.repository import ReferenceRepository

    now = datetime(2026, 8, 10, 12, tzinfo=UTC)
    repository = ReferenceRepository(":memory:")
    repository.upsert_event_reference(
        EventReference(
            reference_id="ref-live",
            owner_user_id="user-1",
            source_profile_id="calendar",
            external_calendar_id="primary",
            external_event_id="event-live",
            display_label="DBだけにある予定",
            start_at=now + timedelta(days=1),
            end_at=now + timedelta(days=1, hours=1),
            timezone="Asia/Tokyo",
        )
    )
    repository.upsert_event_reference(
        EventReference(
            reference_id="ref-expired",
            owner_user_id="user-1",
            source_profile_id="calendar",
            external_calendar_id="primary",
            external_event_id="event-expired",
            display_label="期限切れ予定",
            start_at=now - timedelta(days=5),
            end_at=now - timedelta(days=4),
            timezone="Asia/Tokyo",
        )
    )

    result = CalendarService(
        provider=FakeCalendarProvider(), references=repository
    ).list_events(owner_user_id="user-1", query="DB", now=now)

    assert [item.summary for item in result.items] == ["DBだけにある予定"]
    assert repository.get_event_reference("ref-expired") is None


def test_toolset_exposes_only_composite_calendar_names() -> None:
    from calendar_adapter.fake import FakeCalendarProvider
    from calendar_tool.service import CalendarService
    from calendar_tool.toolset import TOOL_NAMES, CalendarToolset
    from shared_reference.repository import ReferenceRepository

    toolset = CalendarToolset(
        CalendarService(
            provider=FakeCalendarProvider(), references=ReferenceRepository(":memory:")
        )
    )

    assert TOOL_NAMES == (
        "calendar_list_events",
        "calendar_get_event",
        "calendar_resolve_reference",
        "calendar_create_event",
        "calendar_update_event",
        "calendar_delete_event",
    )
    result = toolset.invoke(
        "calendar_list_events", {"owner_user_id": "user-1", "page_size": 10}
    )
    assert result["status"] == "completed"
