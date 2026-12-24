from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from calendar_tool.models import EventDraft, EventPatch


@dataclass(frozen=True, slots=True)
class CalendarAttendee:
    email: str | None = None
    display_name: str | None = None


@dataclass(frozen=True, slots=True)
class ExternalCalendarEvent:
    event_id: str
    owner_user_id: str
    calendar_id: str
    summary: str
    start_at: datetime
    end_at: datetime
    timezone: str
    recurring_parent_id: str | None = None
    has_future_occurrences: bool = False
    is_all_day: bool = False
    location: str | None = None
    attendees: tuple[CalendarAttendee, ...] = ()
    description: str | None = None


class ProviderOutcomeUnknown(RuntimeError):
    """The provider result is unknown; the operation must be reconciled."""


class CalendarProvider(Protocol):
    default_calendar_id: str | None

    def list_events(
        self,
        *,
        owner_user_id: str,
        calendar_id: str | None = None,
        query: str | None = None,
    ) -> list[ExternalCalendarEvent]: ...

    def get_event(
        self, *, owner_user_id: str, calendar_id: str | None, event_id: str
    ) -> ExternalCalendarEvent | None: ...

    def create_event(self, draft: EventDraft) -> ExternalCalendarEvent: ...

    def update_event(
        self, event: ExternalCalendarEvent, patch: EventPatch
    ) -> ExternalCalendarEvent: ...

    def delete_event(self, event: ExternalCalendarEvent) -> None: ...
