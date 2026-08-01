from __future__ import annotations

import os
from collections.abc import Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_TIMEZONE = "Asia/Tokyo"
WEEKDAYS_JA = (
    "月曜日",
    "火曜日",
    "水曜日",
    "木曜日",
    "金曜日",
    "土曜日",
    "日曜日",
)
WEEKDAYS_EN = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


def _system_clock() -> datetime:
    return datetime.now(UTC)


class CurrentDateTimeService:
    """Return a trusted, timezone-aware temporal anchor for an agent turn."""

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
        default_timezone: str | None = None,
    ) -> None:
        self._clock = clock or _system_clock
        self.default_timezone = (
            default_timezone or os.environ.get("HERMES_TIMEZONE") or DEFAULT_TIMEZONE
        )

    def get(self, *, timezone_name: str | None = None) -> dict[str, object]:
        timezone_value = self.default_timezone if timezone_name is None else timezone_name
        zone = self._load_timezone(timezone_value)
        observed = self._clock()
        if observed.tzinfo is None or observed.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        local = observed.astimezone(zone)
        offset = local.strftime("%z")
        offset = f"{offset[:3]}:{offset[3:]}"
        return {
            "status": "completed",
            "datetime": local.isoformat(timespec="seconds"),
            "date": local.date().isoformat(),
            "time": local.time().isoformat(timespec="seconds"),
            "timezone": timezone_value,
            "utc_offset": offset,
            "weekday": WEEKDAYS_JA[local.weekday()],
            "weekday_en": WEEKDAYS_EN[local.weekday()],
            "iso_week": local.isocalendar().week,
            "source": "system_clock",
        }

    @staticmethod
    def _load_timezone(timezone_name: str) -> ZoneInfo:
        try:
            return ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone: {timezone_name}") from exc
