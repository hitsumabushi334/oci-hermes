from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Generic, TypeVar


def _require_aware(value: datetime, field_name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class EventReference:
    """Minimal local reference used to search and reconcile external events."""

    reference_id: str
    owner_user_id: str
    source_profile_id: str
    external_calendar_id: str
    external_event_id: str
    display_label: str
    start_at: datetime
    end_at: datetime
    timezone: str
    recurring_parent_id: str | None = None
    has_future_occurrences: bool = False
    is_all_day: bool = False
    last_accessed_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_aware(self.start_at, "start_at")
        _require_aware(self.end_at, "end_at")
        if self.last_accessed_at is not None:
            _require_aware(self.last_accessed_at, "last_accessed_at")
        if self.end_at < self.start_at:
            raise ValueError("end_at must not precede start_at")
        if (
            not self.reference_id
            or not self.owner_user_id
            or not self.external_event_id
        ):
            raise ValueError(
                "reference_id, owner_user_id, and external_event_id are required"
            )


T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class ReferencePage(Generic[T]):
    items: tuple[T, ...]
    next_page_token: str | None = None


@dataclass(frozen=True, slots=True)
class OperationRecord:
    operation_id: str
    operation_type: str
    status: str
    reference_id: str | None = None
    external_event_id: str | None = None
    result_json: str | None = None
    error_code: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
