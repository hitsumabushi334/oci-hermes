from __future__ import annotations

from datetime import UTC, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from shared_reference.models import EventReference


def calculate_purge_at(reference: EventReference) -> datetime:
    """Return event-end plus two *local calendar days* in the event timezone."""

    try:
        zone = ZoneInfo(reference.timezone)
    except Exception:  # noqa: BLE001 - tzdata availability varies by runtime
        fixed_offsets = {
            "UTC": UTC,
            "Etc/UTC": UTC,
            "Asia/Tokyo": timezone(timedelta(hours=9)),
        }
        try:
            zone = fixed_offsets[reference.timezone]
        except KeyError as exc:
            raise ValueError(f"unknown event timezone: {reference.timezone}") from exc
    local_end = reference.end_at.astimezone(zone)
    purge_date = local_end.date() + timedelta(days=2)
    return datetime.combine(
        purge_date,
        time(local_end.hour, local_end.minute, local_end.second, local_end.microsecond),
        zone,
    )


def purge_expired(repository: object, *, now: datetime | None = None) -> int:
    """Remove expired searchable references while preserving recurring parents."""

    return repository.purge_expired(now=now)
