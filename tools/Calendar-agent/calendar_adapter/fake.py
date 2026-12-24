from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from calendar_tool.models import EventDraft, EventPatch

from .protocol import CalendarProvider, ExternalCalendarEvent, ProviderOutcomeUnknown


class FakeCalendarProvider(CalendarProvider):
    """Deterministic provider used by contract tests and local development."""

    default_calendar_id = None

    def __init__(self) -> None:
        self._events:dict[str, ExternalCalendarEvent] = {}
        self._next_id = 1
        self.create_calls = 0
        self.update_calls = 0
        self.delete_calls = 0
        self.fail_next_create_with_unknown_outcome = False

    @classmethod
    def from_fixture(
        cls, path: Path, *, owner_user_id: str, calendar_id: str, now: datetime | None = None
    ) -> FakeCalendarProvider:
        timezone = ZoneInfo("Asia/Tokyo")
        today = (now or datetime.now(timezone)).astimezone(timezone).date()
        with path.open("rb") as source:
            data = source.read(32769)
        if len(data) > 32768:
            raise ValueError("Calendar fixture exceeds the size limit")
        fixture = json.loads(data)
        if not isinstance(fixture, list) or len(fixture) > 100:
            raise ValueError("Expected a bounded list of fictional Calendar events")
        provider = cls()
        for row in fixture:
            if not isinstance(row, dict) or set(row) != {"day_offset", "start", "end", "title"}:
                raise ValueError("Invalid Calendar fixture event fields")
            offset, title = row["day_offset"], row["title"]
            if type(offset) is not int or not -365 <= offset <= 365:
                raise ValueError("Invalid Calendar fixture day offset")
            if not isinstance(title, str) or not title.strip() or len(title) > 200:
                raise ValueError("Invalid Calendar fixture title")
            day = today + timedelta(days=offset)
            start, end = (time.fromisoformat(row[key]) for key in ("start", "end"))
            if start.tzinfo is not None or end.tzinfo is not None or end <= start:
                raise ValueError("Invalid Calendar fixture time range")
            provider.seed_event(
                owner_user_id=owner_user_id, calendar_id=calendar_id, summary=f"【架空デモ】{title}",
                start_at=datetime.combine(day, start, timezone),
                end_at=datetime.combine(day, end, timezone),
            )
        return provider

    def seed_event(
        self,
        *,
        owner_user_id: str,
        calendar_id: str,
        summary: str,
        start_at: datetime,
        end_at: datetime,
        timezone: str = "Asia/Tokyo",
        event_id: str | None = None,
        recurring_parent_id: str | None = None,
        has_future_occurrences: bool = False,
        is_all_day: bool = False,
    ) -> ExternalCalendarEvent:
        event = ExternalCalendarEvent(
            event_id=event_id or f"fake-event-{self._next_id}",
            owner_user_id=owner_user_id,
            calendar_id=calendar_id,
            summary=summary,
            start_at=start_at,
            end_at=end_at,
            timezone=timezone,
            recurring_parent_id=recurring_parent_id,
            has_future_occurrences=has_future_occurrences,
            is_all_day=is_all_day,
        )
        self._events[event.event_id] = event
        self._next_id += 1
        return event

    def list_events(
        self,
        *,
        owner_user_id: str,
        calendar_id: str | None = None,
        query: str | None = None,
    ) -> list[ExternalCalendarEvent]:
        query_folded = query.casefold() if query else None
        events = [
            event
            for event in self._events.values()
            if event.owner_user_id == owner_user_id
            and (calendar_id is None or event.calendar_id == calendar_id)
            and (query_folded is None or query_folded in event.summary.casefold())
        ]
        return sorted(events, key=lambda event: (event.start_at, event.event_id))

    def get_event(
        self, *, owner_user_id: str, calendar_id: str | None, event_id: str
    ) -> ExternalCalendarEvent | None:
        event = self._events.get(event_id)
        if (
            event is None
            or event.owner_user_id != owner_user_id
            or (calendar_id is not None and event.calendar_id != calendar_id)
        ):
            return None
        return event

    def create_event(self, draft: EventDraft) -> ExternalCalendarEvent:
        self.create_calls += 1
        if self.fail_next_create_with_unknown_outcome:
            self.fail_next_create_with_unknown_outcome = False
            raise ProviderOutcomeUnknown(
                "provider response was lost after create submission"
            )
        return self.seed_event(
            owner_user_id=draft.owner_user_id,
            calendar_id=draft.calendar_id,
            summary=draft.summary,
            start_at=draft.start_at,
            end_at=draft.end_at,
            timezone=draft.timezone,
            recurring_parent_id=draft.recurring_parent_id,
            has_future_occurrences=draft.has_future_occurrences,
            is_all_day=draft.is_all_day,
        )

    def update_event(
        self, event: ExternalCalendarEvent, patch: EventPatch
    ) -> ExternalCalendarEvent:
        self.update_calls += 1
        updated = ExternalCalendarEvent(
            event_id=event.event_id,
            owner_user_id=event.owner_user_id,
            calendar_id=event.calendar_id,
            summary=patch.summary if patch.summary is not None else event.summary,
            start_at=patch.start_at if patch.start_at is not None else event.start_at,
            end_at=patch.end_at if patch.end_at is not None else event.end_at,
            timezone=patch.timezone if patch.timezone is not None else event.timezone,
            recurring_parent_id=event.recurring_parent_id,
            has_future_occurrences=event.has_future_occurrences,
            is_all_day=patch.is_all_day
            if patch.is_all_day is not None
            else event.is_all_day,
        )
        self._events[event.event_id] = updated
        return updated

    def delete_event(self, event: ExternalCalendarEvent) -> None:
        self.delete_calls += 1
        self._events.pop(event.event_id, None)
