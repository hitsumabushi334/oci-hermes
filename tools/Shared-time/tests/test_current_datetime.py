from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parents[3]
TIME_ROOT = REPO_ROOT / "tools" / "Shared-time"
sys.path.insert(0, str(TIME_ROOT))


def test_current_datetime_returns_local_date_time_and_weekday() -> None:
    from secretary_time.service import CurrentDateTimeService

    service = CurrentDateTimeService(
        clock=lambda: datetime(2026, 8, 1, 0, 30, tzinfo=UTC)
    )

    result = service.get()

    assert result == {
        "status": "completed",
        "datetime": "2026-08-01T09:30:00+09:00",
        "date": "2026-08-01",
        "time": "09:30:00",
        "timezone": "Asia/Tokyo",
        "utc_offset": "+09:00",
        "weekday": "土曜日",
        "weekday_en": "Saturday",
        "iso_week": 31,
        "source": "system_clock",
    }


def test_current_datetime_accepts_a_valid_timezone() -> None:
    from secretary_time.service import CurrentDateTimeService

    service = CurrentDateTimeService(
        clock=lambda: datetime(2026, 8, 1, 0, 30, tzinfo=UTC)
    )

    result = service.get(timezone_name="America/Los_Angeles")

    assert result["datetime"] == "2026-07-31T17:30:00-07:00"
    assert result["weekday_en"] == "Friday"


def test_current_datetime_rejects_unknown_timezone() -> None:
    from secretary_time.service import CurrentDateTimeService

    with pytest.raises(ValueError, match="unknown timezone"):
        CurrentDateTimeService().get(timezone_name="Mars/Olympus")


def test_current_datetime_rejects_empty_timezone() -> None:
    from secretary_time.service import CurrentDateTimeService

    with pytest.raises(ValueError, match="unknown timezone"):
        CurrentDateTimeService().get(timezone_name="")
