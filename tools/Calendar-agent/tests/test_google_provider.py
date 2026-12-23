from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from calendar_adapter.google import (
    GoogleCalendarError,
    GoogleCalendarProvider,
    parse_google_event,
)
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


class _GoogleWithOneSharedCalendar:
    """Answers like Google does for a service account: only the shared calendar holds the event."""

    calendar = "/calendars/user%40example.com/events"

    def __init__(self) -> None:
        self.event = {
            "id": "eagjbnap",
            "summary": "診察",
            "start": {"dateTime": "2026-12-24T10:00:00+09:00"},
            "end": {"dateTime": "2026-12-24T10:30:00+09:00"},
        }

    def request(self, method: str, url: str, **_kwargs: object) -> Mock:
        if method == "GET" and url.endswith(self.calendar):
            return Mock(status_code=200, json=lambda: {"items": [self.event]})
        if method == "POST" and url.endswith(self.calendar):
            return Mock(status_code=200, json=lambda: self.event)
        if self.event and url.endswith(f"{self.calendar}/eagjbnap"):
            if method == "DELETE":
                self.event = {}
                return Mock(status_code=204)
            if method == "PATCH":
                self.event |= _kwargs["json"]
            return Mock(status_code=200, json=lambda: self.event)
        return Mock(status_code=404, json=lambda: {"error": "notFound"})


def test_event_id_from_list_can_be_fetched_from_the_configured_calendar() -> None:
    provider = GoogleCalendarProvider(
        default_calendar_id="user@example.com", session=_GoogleWithOneSharedCalendar()
    )
    tools = CalendarToolset(CalendarService(provider=provider, references=ReferenceRepository(":memory:")))

    [listed] = tools.invoke("calendar_list_events", {"owner_user_id": "discord:123"})["items"]
    fetched = tools.invoke(
        "calendar_get_event",
        {"owner_user_id": "discord:123", "external_event_id": listed["external_event_id"]},
    )

    assert fetched["status"] == "completed"
    assert fetched["items"] == [listed]


def test_primary_means_the_configured_calendar_not_the_service_accounts_own() -> None:
    session = Mock(wraps=_GoogleWithOneSharedCalendar())
    provider = GoogleCalendarProvider(default_calendar_id="user@example.com", session=session)
    tools = CalendarToolset(CalendarService(provider=provider, references=ReferenceRepository(":memory:")))

    listed = tools.invoke("calendar_list_events", {"owner_user_id": "discord:123", "calendar_id": "primary"})
    created = tools.invoke(
        "calendar_create_event",
        {
            "owner_user_id": "discord:123",
            "source_profile_id": "calendar",
            "calendar_id": "primary",
            "summary": "診察",
            "start_at": "2026-12-24T10:00:00+09:00",
            "end_at": "2026-12-24T10:30:00+09:00",
            "timezone": "Asia/Tokyo",
        },
    )

    assert [item["external_event_id"] for item in listed["items"]] == ["eagjbnap"]
    assert created["status"] == "completed"
    [post] = [call for call in session.request.call_args_list if call.args[0] == "POST"]
    assert post.args[1].endswith("/calendars/user%40example.com/events")


def _tools_on_one_shared_calendar() -> tuple[CalendarToolset, _GoogleWithOneSharedCalendar]:
    google = _GoogleWithOneSharedCalendar()
    provider = GoogleCalendarProvider(default_calendar_id="user@example.com", session=google)
    return CalendarToolset(CalendarService(provider=provider, references=ReferenceRepository(":memory:"))), google


def test_event_the_bot_did_not_create_can_be_changed_and_deleted_from_the_list() -> None:
    tools, google = _tools_on_one_shared_calendar()
    owner = {"owner_user_id": "hermes-session:a"}

    [listed] = tools.invoke("calendar_list_events", owner)["items"]
    target = {**owner, "reference_id": listed["reference_id"]}
    resolved = tools.invoke("calendar_resolve_reference", {**target, "operation_type": "update"})
    updated = tools.invoke("calendar_update_event", {**target, "patch": {"summary": "再診"}})

    assert resolved["items"] == [listed]
    assert updated["status"] == "completed"
    assert google.event["summary"] == "再診"
    assert tools.invoke("calendar_delete_event", target)["status"] == "completed"
    assert google.event == {}


def test_name_and_time_can_be_changed_together() -> None:
    tools, google = _tools_on_one_shared_calendar()
    patch = {
        "summary": "再診",
        "start_at": "2026-12-24T15:00:00+09:00",
        "end_at": "2026-12-24T15:30:00+09:00",
    }

    tools.invoke(
        "calendar_update_event",
        {"owner_user_id": "hermes-session:a", "reference_id": "calendar-ref-eagjbnap", "patch": patch},
    )

    assert google.event["summary"] == "再診"
    assert google.event["start"]["dateTime"] == patch["start_at"]


def test_reference_from_one_conversation_works_in_another() -> None:
    tools, google = _tools_on_one_shared_calendar()
    created = tools.invoke(
        "calendar_create_event",
        {
            "owner_user_id": "hermes-session:a",
            "calendar_id": "primary",
            "summary": "診察",
            "start_at": "2026-12-24T10:00:00+09:00",
            "end_at": "2026-12-24T10:30:00+09:00",
            "timezone": "Asia/Tokyo",
        },
    )
    target = {"owner_user_id": "hermes-session:b", "reference_id": created["reference_id"]}

    fetched = tools.invoke("calendar_get_event", target)
    deleted = tools.invoke("calendar_delete_event", target)

    assert fetched["reference_id"] == created["reference_id"]
    assert deleted["status"] == "completed"
    assert google.event == {}


def test_each_conversation_keeps_its_own_recent_operations() -> None:
    tools, _google = _tools_on_one_shared_calendar()
    created = tools.invoke(
        "calendar_create_event",
        {
            "owner_user_id": "hermes-session:a",
            "calendar_id": "primary",
            "summary": "診察",
            "start_at": "2026-12-24T10:00:00+09:00",
            "end_at": "2026-12-24T10:30:00+09:00",
            "timezone": "Asia/Tokyo",
        },
    )
    tools.invoke(
        "calendar_update_event",
        {
            "owner_user_id": "hermes-session:b",
            "reference_id": created["reference_id"],
            "patch": {"summary": "再診"},
        },
    )

    def recent(owner: str, operation_type: str) -> list[str]:
        operations = tools.service.references.list_operations(owner_user_id=owner, operation_type=operation_type)
        return [operation.reference_id for operation in operations]

    assert recent("hermes-session:a", "create") == [created["reference_id"]]
    assert recent("hermes-session:a", "update") == []
    assert recent("hermes-session:b", "create") == []
    assert recent("hermes-session:b", "update") == [created["reference_id"]]
    for owner, operation_type in [("hermes-session:a", "create"), ("hermes-session:b", "update")]:
        resolved = tools.invoke(
            "calendar_resolve_reference", {"owner_user_id": owner, "operation_type": operation_type}
        )
        assert resolved["reference_id"] == created["reference_id"]


def test_event_from_another_calendar_gets_no_reference_that_points_at_the_configured_one() -> None:
    copy = {
        "id": "invite",
        "summary": "会議",
        "start": {"dateTime": "2026-12-24T10:00:00+09:00"},
        "end": {"dateTime": "2026-12-24T10:30:00+09:00"},
    }
    provider = GoogleCalendarProvider(default_calendar_id="user@example.com")
    provider._request = Mock(return_value={"items": [copy]})
    tools = CalendarToolset(CalendarService(provider=provider, references=ReferenceRepository(":memory:")))

    def listed(calendar_id: str) -> object:
        arguments = {"owner_user_id": "hermes-session:a", "calendar_id": calendar_id}
        return tools.invoke("calendar_list_events", arguments)["items"][0]["reference_id"]

    assert listed("team@example.com") is None
    assert listed("user@example.com") == "calendar-ref-invite"


def test_reference_keeps_the_calendar_it_was_created_in_for_every_conversation() -> None:
    provider = GoogleCalendarProvider(default_calendar_id="user@example.com")
    event = {
        "id": "invite",
        "summary": "会議",
        "start": {"dateTime": "2026-12-24T10:00:00+09:00"},
        "end": {"dateTime": "2026-12-24T10:30:00+09:00"},
    }
    provider._request = Mock(return_value=event)
    tools = CalendarToolset(CalendarService(provider=provider, references=ReferenceRepository(":memory:")))
    created = tools.invoke(
        "calendar_create_event",
        {
            "owner_user_id": "hermes-session:a",
            "calendar_id": "team@example.com",
            "summary": "会議",
            "start_at": "2026-12-24T10:00:00+09:00",
            "end_at": "2026-12-24T10:30:00+09:00",
            "timezone": "Asia/Tokyo",
        },
    )

    tools.invoke(
        "calendar_delete_event",
        {"owner_user_id": "hermes-session:b", "reference_id": created["reference_id"]},
    )

    [delete] = [call for call in provider._request.call_args_list if call.args[0] == "DELETE"]
    assert delete.args[1] == "/calendars/team%40example.com/events/invite"


@pytest.mark.parametrize("removed_by", ["delete", "retention"])
def test_used_up_reference_never_reaches_the_copy_in_the_configured_calendar(removed_by: str) -> None:
    event = {
        "id": "invite",
        "summary": "会議",
        "start": {"dateTime": "2026-12-24T10:00:00+09:00"},
        "end": {"dateTime": "2026-12-24T10:30:00+09:00"},
    }
    calendars = {"team%40example.com": event, "user%40example.com": event}

    def request(method: str, path: str, **_kwargs: object) -> dict | None:
        calendar = path.split("/")[2]
        if method == "GET" and path.endswith("/events"):
            return {"items": [calendars[calendar]]}
        if method != "POST" and calendar not in calendars:
            raise GoogleCalendarError("Google Calendar API returned 404: notFound")
        return calendars.pop(calendar) if method == "DELETE" else event

    provider = GoogleCalendarProvider(default_calendar_id="user@example.com")
    provider._request = request
    tools = CalendarToolset(CalendarService(provider=provider, references=ReferenceRepository(":memory:")))
    owner = {"owner_user_id": "hermes-session:a"}
    created = tools.invoke(
        "calendar_create_event",
        {
            **owner,
            "calendar_id": "team@example.com",
            "summary": "会議",
            "start_at": "2026-12-24T10:00:00+09:00",
            "end_at": "2026-12-24T10:30:00+09:00",
            "timezone": "Asia/Tokyo",
        },
    )
    target = {**owner, "reference_id": created["reference_id"]}
    if removed_by == "delete":
        assert tools.invoke("calendar_delete_event", target)["status"] == "completed"
    else:
        tools.service.references.purge_expired(now=datetime(2027, 1, 1, tzinfo=UTC))
        del calendars["team%40example.com"]

    repeated = tools.invoke("calendar_delete_event", target)

    assert repeated["status"] == "error"
    assert list(calendars) == ["user%40example.com"]
    assert tools.invoke("calendar_list_events", owner)["items"][0]["reference_id"] is None


def test_deleting_an_unknown_reference_is_not_reported_as_done() -> None:
    tools, google = _tools_on_one_shared_calendar()

    result = tools.invoke(
        "calendar_delete_event", {"owner_user_id": "hermes-session:a", "reference_id": "calendar-ref-unknown"}
    )

    assert result["status"] == "error"
    assert google.event["id"] == "eagjbnap"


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
