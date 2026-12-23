from __future__ import annotations

"""Google Calendar provider for the existing CalendarService boundary.

The agent-facing surface remains ``calendar_tool.CalendarToolset``.  This
module only translates the provider protocol to Google Calendar v3 and keeps
Google authentication lazy so the deterministic fake provider and unit tests
do not need the Google SDK installed.
"""

import json
import os
from datetime import UTC, date, datetime, time
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from calendar_tool.models import EventDraft, EventPatch

from .protocol import CalendarAttendee, ExternalCalendarEvent, ProviderOutcomeUnknown


class GoogleCalendarError(RuntimeError):
    """A non-successful Google Calendar API operation."""


def _timezone(name: str | None, default: str) -> ZoneInfo:
    selected = name or default
    try:
        return ZoneInfo(selected)
    except ZoneInfoNotFoundError as exc:
        raise GoogleCalendarError(f"unknown timezone: {selected}") from exc


def _parse_datetime(value: str, *, timezone: str) -> datetime:
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=_timezone(timezone, timezone))
    return parsed


def _parse_boundary(
    boundary: dict[str, Any], *, default_timezone: str
) -> tuple[datetime, bool, str]:
    if "dateTime" in boundary:
        timezone_name = str(boundary.get("timeZone") or default_timezone)
        return (
            _parse_datetime(str(boundary["dateTime"]), timezone=timezone_name),
            False,
            timezone_name,
        )
    if "date" in boundary:
        timezone_name = str(boundary.get("timeZone") or default_timezone)
        local_date = date.fromisoformat(str(boundary["date"]))
        return (
            datetime.combine(local_date, time.min, tzinfo=_timezone(timezone_name, default_timezone)),
            True,
            timezone_name,
        )
    raise GoogleCalendarError("Google event boundary must contain dateTime or date")


def parse_google_event(
    payload: dict[str, Any],
    *,
    owner_user_id: str,
    calendar_id: str,
    default_timezone: str = "Asia/Tokyo",
) -> ExternalCalendarEvent:
    """Convert one Google event resource to the repository's typed event."""

    event_id = str(payload.get("id") or "")
    if not event_id:
        raise GoogleCalendarError("Google event has no id")
    start, start_all_day, start_timezone = _parse_boundary(
        dict(payload.get("start") or {}), default_timezone=default_timezone
    )
    end, end_all_day, end_timezone = _parse_boundary(
        dict(payload.get("end") or {}), default_timezone=default_timezone
    )
    if start_all_day != end_all_day:
        raise GoogleCalendarError("Google event start/end granularity differs")
    timezone_name = start_timezone or end_timezone or default_timezone
    recurring_parent_id = payload.get("recurringEventId")
    recurring_rules = payload.get("recurrence")
    return ExternalCalendarEvent(
        event_id=event_id,
        owner_user_id=owner_user_id,
        calendar_id=calendar_id,
        summary=str(payload.get("summary") or "(無題)"),
        start_at=start,
        end_at=end,
        timezone=timezone_name,
        recurring_parent_id=str(recurring_parent_id) if recurring_parent_id else None,
        has_future_occurrences=bool(recurring_parent_id or recurring_rules),
        is_all_day=start_all_day,
        location=payload.get("location") or None,
        attendees=tuple(
            CalendarAttendee(email=item.get("email"), display_name=item.get("displayName"))
            for item in payload.get("attendees") or ()
            if item.get("email") or item.get("displayName")
        ),
        description=payload.get("description") or None,
    )


def _rfc3339(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise GoogleCalendarError("calendar datetime must be timezone-aware")
    return value.isoformat(timespec="seconds")


def _event_body(
    *,
    summary: str,
    start_at: datetime,
    end_at: datetime,
    timezone: str,
    is_all_day: bool,
) -> dict[str, Any]:
    if is_all_day:
        zone = _timezone(timezone, timezone)
        return {
            "summary": summary,
            "start": {"date": start_at.astimezone(zone).date().isoformat()},
            "end": {"date": end_at.astimezone(zone).date().isoformat()},
        }
    return {
        "summary": summary,
        "start": {"dateTime": _rfc3339(start_at), "timeZone": timezone},
        "end": {"dateTime": _rfc3339(end_at), "timeZone": timezone},
    }


class GoogleCalendarProvider:
    """Provider implementation consumed by ``CalendarService``.

    ``session`` is injectable for integration tests.  In production an
    AuthorizedSession is created from a service-account JSON value or file.
    """

    def __init__(
        self,
        *,
        service_account_json: str | None = None,
        service_account_file: str | None = None,
        default_calendar_id: str | None = None,
        default_timezone: str | None = None,
        base_url: str = "https://www.googleapis.com/calendar/v3",
        timeout: float = 20.0,
        session: Any | None = None,
        read_only: bool = False,
    ) -> None:
        self.default_calendar_id = default_calendar_id or os.getenv(
            "GOOGLE_CALENDAR_ID", "primary"
        )
        self.default_timezone = default_timezone or os.getenv(
            "HERMES_TIMEZONE", "Asia/Tokyo"
        )
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._session = session
        self._scope = "https://www.googleapis.com/auth/calendar" + (".readonly" if read_only else "")
        self._service_account_json = service_account_json or os.getenv(
            "GOOGLE_SERVICE_ACCOUNT_JSON"
        )
        self._service_account_file = service_account_file or os.getenv(
            "GOOGLE_SERVICE_ACCOUNT_FILE"
        )

    @property
    def session(self) -> Any:
        if self._session is None:
            try:
                from google.auth.transport.requests import AuthorizedSession
                from google.oauth2.service_account import Credentials
            except ImportError as exc:  # pragma: no cover - environment dependent
                raise GoogleCalendarError(
                    "google-auth[requests] (with requests) is required for CALENDAR_PROVIDER=google"
                ) from exc
            credentials_info: dict[str, Any] | None = None
            if self._service_account_json:
                try:
                    credentials_info = json.loads(self._service_account_json)
                except json.JSONDecodeError as exc:
                    raise GoogleCalendarError(
                        "GOOGLE_SERVICE_ACCOUNT_JSON is not valid JSON"
                    ) from exc
            if credentials_info is not None:
                credentials = Credentials.from_service_account_info(
                    credentials_info,
                    scopes=[self._scope],
                )
            elif self._service_account_file:
                credentials = Credentials.from_service_account_file(
                    self._service_account_file,
                    scopes=[self._scope],
                )
            else:
                raise GoogleCalendarError(
                    "set GOOGLE_SERVICE_ACCOUNT_JSON or GOOGLE_SERVICE_ACCOUNT_FILE"
                )
            self._session = AuthorizedSession(credentials)
        return self._session

    def _request(
        self,
        method: str,
        path: str,
        *,
        expected: tuple[int, ...] = (200,),
        **kwargs: Any,
    ) -> dict[str, Any] | None:
        try:
            response = self.session.request(
                method,
                f"{self.base_url}{path}",
                timeout=self.timeout,
                **kwargs,
            )
        except Exception as exc:
            raise ProviderOutcomeUnknown(f"Google request failed: {type(exc).__name__}") from exc
        if response.status_code not in expected:
            try:
                detail = response.json()
            except (ValueError, TypeError, AttributeError):  # pragma: no cover - malformed upstream response
                detail = response.text[:500]
            raise GoogleCalendarError(
                f"Google Calendar API returned {response.status_code}: {detail}"
            )
        if response.status_code == 204:
            return None
        try:
            return dict(response.json())
        except Exception as exc:  # pragma: no cover - malformed upstream response
            raise GoogleCalendarError("Google Calendar response was not JSON") from exc

    def _select_calendar(self, calendar_id: str | None) -> str:
        # Google resolves "primary" to the service account's own calendar, which the user never sees.
        if not calendar_id or calendar_id == "primary":
            return self.default_calendar_id
        return calendar_id

    @staticmethod
    def _calendar_path(calendar_id: str) -> str:
        return f"/calendars/{quote(calendar_id, safe='')}"

    def list_events(
        self,
        *,
        owner_user_id: str,
        calendar_id: str | None = None,
        query: str | None = None,
    ) -> list[ExternalCalendarEvent]:
        selected_calendar = self._select_calendar(calendar_id)
        params: dict[str, Any] = {
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": 250,
            "timeMin": datetime.now(UTC).isoformat(),
        }
        if query:
            params["q"] = query
        payload = self._request(
            "GET",
            f"{self._calendar_path(selected_calendar)}/events",
            params=params,
        ) or {}
        return [
            parse_google_event(
                item,
                owner_user_id=owner_user_id,
                calendar_id=selected_calendar,
                default_timezone=self.default_timezone,
            )
            for item in payload.get("items", [])
            if item.get("status") != "cancelled"
        ]

    def get_event(
        self, *, owner_user_id: str, calendar_id: str | None, event_id: str
    ) -> ExternalCalendarEvent | None:
        calendar_id = self._select_calendar(calendar_id)
        try:
            payload = self._request(
                "GET",
                f"{self._calendar_path(calendar_id)}/events/{quote(event_id, safe='')}",
                expected=(200,),
            )
        except GoogleCalendarError as exc:
            if "returned 404" in str(exc):
                return None
            raise
        if payload is None or payload.get("status") == "cancelled":
            return None
        return parse_google_event(
            payload,
            owner_user_id=owner_user_id,
            calendar_id=calendar_id,
            default_timezone=self.default_timezone,
        )

    def create_event(self, draft: EventDraft) -> ExternalCalendarEvent:
        calendar_id = self._select_calendar(draft.calendar_id)
        payload = self._request(
            "POST",
            f"{self._calendar_path(calendar_id)}/events",
            params={"sendUpdates": "none"},
            json=_event_body(
                summary=draft.summary,
                start_at=draft.start_at,
                end_at=draft.end_at,
                timezone=draft.timezone,
                is_all_day=draft.is_all_day,
            ),
            expected=(200, 201),
        )
        if payload is None:
            raise ProviderOutcomeUnknown("Google create returned no event")
        return parse_google_event(
            payload,
            owner_user_id=draft.owner_user_id,
            calendar_id=calendar_id,
            default_timezone=self.default_timezone,
        )

    def update_event(self, event: ExternalCalendarEvent, patch: EventPatch) -> ExternalCalendarEvent:
        body: dict[str, Any] = {}
        if any(value is not None for value in (patch.start_at, patch.end_at, patch.timezone, patch.is_all_day)):
            start_at = patch.start_at or event.start_at
            end_at = patch.end_at or event.end_at
            body.update(
                _event_body(
                    summary=event.summary,
                    start_at=start_at,
                    end_at=end_at,
                    timezone=patch.timezone or event.timezone,
                    is_all_day=patch.is_all_day if patch.is_all_day is not None else event.is_all_day,
                )
            )
            body.pop("summary", None)
        if patch.summary is not None:
            body["summary"] = patch.summary
        if not body:
            return event
        payload = self._request(
            "PATCH",
            f"{self._calendar_path(event.calendar_id)}/events/{quote(event.event_id, safe='')}",
            params={"sendUpdates": "none"},
            json=body,
            expected=(200,),
        )
        if payload is None:
            raise ProviderOutcomeUnknown("Google update returned no event")
        return parse_google_event(
            payload,
            owner_user_id=event.owner_user_id,
            calendar_id=event.calendar_id,
            default_timezone=self.default_timezone,
        )

    def delete_event(self, event: ExternalCalendarEvent) -> None:
        self._request(
            "DELETE",
            f"{self._calendar_path(event.calendar_id)}/events/{quote(event.event_id, safe='')}",
            params={"sendUpdates": "none"},
            expected=(200, 204),
        )
