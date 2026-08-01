"""Self-contained time service shipped with the Hermes plugin."""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Asia/Tokyo"
_WEEKDAYS_JA = ("月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日", "日曜日")
_WEEKDAYS_EN = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _system_clock() -> datetime:
    return datetime.now(UTC)


class CurrentDateTimeService:
    """Return an explicit, timezone-aware current-time snapshot."""

    def __init__(
        self,
        clock: Callable[[], datetime] | None = None,
        default_timezone: str | None = None,
    ) -> None:
        self._clock = clock or _system_clock
        self._default_timezone = (
            default_timezone or os.getenv("HERMES_TIMEZONE") or DEFAULT_TIMEZONE
        )

    def get(self, timezone_name: str | None = None) -> dict[str, object]:
        timezone_name = self._default_timezone if timezone_name is None else timezone_name
        try:
            timezone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone: {timezone_name}") from exc

        now = self._clock()
        if now.tzinfo is None:
            raise ValueError("clock must return an aware datetime")
        local = now.astimezone(timezone)
        offset = local.utcoffset()
        if offset is None:
            raise ValueError(f"timezone has no UTC offset: {timezone_name}")
        offset_minutes = int(offset.total_seconds() // 60)
        sign = "+" if offset_minutes >= 0 else "-"
        offset_minutes = abs(offset_minutes)
        utc_offset = f"{sign}{offset_minutes // 60:02d}:{offset_minutes % 60:02d}"
        weekday_index = local.weekday()
        return {
            "status": "completed",
            "datetime": local.isoformat(timespec="seconds"),
            "date": local.date().isoformat(),
            "time": local.time().isoformat(timespec="seconds"),
            "timezone": timezone_name,
            "utc_offset": utc_offset,
            "weekday": _WEEKDAYS_JA[weekday_index],
            "weekday_en": _WEEKDAYS_EN[weekday_index],
            "iso_week": local.isocalendar().week,
            "source": "system_clock",
        }
