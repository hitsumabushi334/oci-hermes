from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from calendar_adapter.protocol import CalendarAttendee


def _require_aware(value: datetime | None, field_name: str) -> None:
    if value is not None and (value.tzinfo is None or value.utcoffset() is None):
        raise ValueError(f"{field_name} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class EventDraft:
    owner_user_id: str
    source_profile_id: str
    calendar_id: str
    summary: str
    start_at: datetime
    end_at: datetime
    timezone: str
    recurring_parent_id: str | None = None
    has_future_occurrences: bool = False
    is_all_day: bool = False

    def __post_init__(self) -> None:
        _require_aware(self.start_at, "start_at")
        _require_aware(self.end_at, "end_at")
        if self.end_at < self.start_at:
            raise ValueError("end_at must not precede start_at")
        if not self.summary.strip():
            raise ValueError("summary must not be empty")


@dataclass(frozen=True, slots=True)
class EventPatch:
    summary: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    timezone: str | None = None
    is_all_day: bool | None = None

    def __post_init__(self) -> None:
        _require_aware(self.start_at, "start_at")
        _require_aware(self.end_at, "end_at")
        if (
            self.start_at is not None
            and self.end_at is not None
            and self.end_at < self.start_at
        ):
            raise ValueError("end_at must not precede start_at")


@dataclass(frozen=True, slots=True)
class CalendarCandidate:
    reference_id: str | None
    external_event_id: str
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


@dataclass(frozen=True, slots=True)
class ToolResult:
    status: str
    summary_ja: str
    operation_id: str | None = None
    reference_id: str | None = None
    external_event_id: str | None = None
    items: tuple[CalendarCandidate, ...] = field(default_factory=tuple)
    next_page_token: str | None = None
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ToolResult:
        return cls(
            status=data["status"],
            summary_ja=data["summary_ja"],
            operation_id=data.get("operation_id"),
            reference_id=data.get("reference_id"),
            external_event_id=data.get("external_event_id"),
            items=tuple(
                CalendarCandidate(
                    reference_id=item.get("reference_id"),
                    external_event_id=item["external_event_id"],
                    calendar_id=item["calendar_id"],
                    summary=item["summary"],
                    start_at=datetime.fromisoformat(item["start_at"]),
                    end_at=datetime.fromisoformat(item["end_at"]),
                    timezone=item["timezone"],
                    recurring_parent_id=item.get("recurring_parent_id"),
                    has_future_occurrences=item.get("has_future_occurrences", False),
                    is_all_day=item.get("is_all_day", False),
                    location=item.get("location"),
                    attendees=tuple(CalendarAttendee(**attendee) for attendee in item.get("attendees", ())),
                    description=item.get("description"),
                )
                for item in data.get("items", [])
            ),
            next_page_token=data.get("next_page_token"),
            warnings=tuple(data.get("warnings", [])),
        )
