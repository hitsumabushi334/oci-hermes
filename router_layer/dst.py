from __future__ import annotations

import json
import re
import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")
Lane = tuple[str, str, str, str]
_DAY = re.compile(
    r"明後日|明日|今日|\d{4}-\d{2}-\d{2}"
    r"|(?:再来|来|今|先)(?:週|月)|週末|\d{1,2}月\s*\d{1,2}日"
)
_PERIOD = re.compile(r"午前|午後|終日")
_COMPANY = re.compile(
    r"(?:株式会社|合同会社)[ \t]*"
    r"(?:(?!(?:と|や|または)(?:株式会社|合同会社))[\w・＆&ー]){1,60}"
)
_COMPANY_SUFFIX = re.compile(
    r"面接|について|に関(?:する|して)|では|じゃ|です|との|と(?:の比較|比較|取引)"
    r"|の(?=(?:正しい|正確な|詳しい|最新の)?(?:主力|製品|事業|会社概要|公式|売上|情報|概要))"
    r"|[をはがにで](?=主力|製品|正し|調べ|検索|比較|知り|教え|確認|有名|候補|対象|合って|違う)"
    r"|(?<![ぁ-ゖ])[はがをのでにと](?=\Z)"
)
_CORRECTION = re.compile(r"訂正|ではなく|じゃなく|会社名(?:は|を)|別の会社|変更|違う")
_COMPANY_REFERENCE = re.compile(r"(?:その|あの|同じ|さっきの|先ほどの)(?:会社|企業)|同社")
_CALENDAR_CONTEXT = re.compile(r"予定|日程|面接|面談|会議|空き|スケジュール|カレンダー")
_RESEARCH_CONTEXT = re.compile(r"製品|サービス|出典|発表|公開|発売|事業|売上")
_REPLACES = re.compile(r"ではなく|じゃなく")
_EVENT_FIELDS = ("event_id", "reference_id", "title", "start_jst", "end_jst")
_USER_FIELDS = frozenset({"target_date_jst", "time_filter", "company_candidates"})


@dataclass(frozen=True)
class Company:
    name: str
    source: str
    confidence: str


@dataclass(frozen=True)
class Event:
    event_id: str
    reference_id: str | None
    title: str
    start_jst: str
    end_jst: str


@dataclass(frozen=True)
class State:
    version: int = 0
    turn: int = 0
    target_date_jst: str | None = None
    time_filter: str | None = None
    event_refs: tuple[Event, ...] = ()
    company_candidates: tuple[Company, ...] = ()
    contains_restricted: bool = False


@dataclass(frozen=True)
class Ticket:
    lane: Lane
    turn: int
    base_version: int
    received_at: datetime


@dataclass
class _Entry:
    state: State
    ticket: Ticket
    explicit_company: bool = False
    events: tuple[Event, ...] | None = None


def is_restricted(text: str) -> bool:
    return "RESTRICTED" in text


def company_names(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(
        name for match in _COMPANY.findall(text)
        if (name := _COMPANY_SUFFIX.split(match, maxsplit=1)[0].strip())
        not in ("株式会社", "合同会社")
    ))


def requested_companies(text: str) -> tuple[str, ...]:
    return company_names(_REPLACES.split(text)[-1])


def _company_update(text: str) -> bool:
    return bool(_COMPANY.search(text) or _CORRECTION.search(text))


def is_company_reference(text: str) -> bool:
    return bool(_COMPANY_REFERENCE.search(text))


def _calendar_scope(text: str) -> tuple[str | None, str | None]:
    if _RESEARCH_CONTEXT.search(text) or (
        is_company_reference(text) and not _CALENDAR_CONTEXT.search(text)
    ):
        return None, None
    days, periods = _DAY.findall(text), _PERIOD.findall(text)
    return days[-1] if days else None, periods[-1] if periods else None


def can_use_prior_company(text: str) -> bool:
    return is_company_reference(text) and not (_company_update(text) or any(_calendar_scope(text)))


def extract_user_patch(text: str, received_at: datetime) -> dict[str, object]:
    patch: dict[str, object] = {}
    day, period = _calendar_scope(text)
    if day is not None:
        relative = {"今日": 0, "明日": 1, "明後日": 2}
        try:
            target = (
                received_at.astimezone(JST).date() + timedelta(days=relative[day])
                if day in relative else date.fromisoformat(day) if "-" in day else None
            )
            patch["target_date_jst"] = target.isoformat() if target is not None else None
        except ValueError:
            patch["target_date_jst"] = None
    if period is not None:
        patch["time_filter"] = None if period == "終日" else period
    if _company_update(text):
        patch["company_candidates"] = tuple(
            Company(name, "user", "confirmed") for name in requested_companies(text)[:10]
        )
    return patch


def parse_user_json_patch(raw: str, text: str) -> dict[str, object]:
    operations = json.loads(raw)
    if not isinstance(operations, list) or len(operations) > len(_USER_FIELDS):
        raise ValueError("invalid DST patch")
    patch: dict[str, object] = {}
    for operation in operations:
        if not isinstance(operation, dict):
            raise ValueError("invalid DST patch operation")
        op, path = operation.get("op"), operation.get("path")
        if not isinstance(path, str) or not path.startswith("/") or path[1:] not in _USER_FIELDS:
            raise ValueError("invalid DST patch path")
        field = path[1:]
        if field in patch:
            raise ValueError("repeated DST patch path")
        if op == "remove" and set(operation) == {"op", "path"}:
            value = [] if field == "company_candidates" else None
        elif op in ("add", "replace") and set(operation) == {"op", "path", "value"}:
            value = operation["value"]
        else:
            raise ValueError("unsupported DST patch operation")
        if field == "company_candidates":
            if not isinstance(value, list) or len(value) > 10 or any(
                not isinstance(name, str) or not name or name not in text for name in value
            ):
                raise ValueError("invalid DST company candidates")
            value = tuple(Company(name, "user", "confirmed") for name in value)
        patch[field] = value
    return patch


def _event(raw: object) -> Event | None:
    if not isinstance(raw, Mapping) or set(raw) != set(_EVENT_FIELDS):
        return None
    for field in _EVENT_FIELDS:
        value = raw[field]
        if field == "reference_id" and value is None:
            continue
        if not isinstance(value, str) or not value.strip() or len(value) > 300:
            return None
    try:
        start, end = (datetime.fromisoformat(raw[key]) for key in ("start_jst", "end_jst"))
        if start.tzinfo is None or end.tzinfo is None or end < start:
            return None
    except ValueError:
        return None
    return Event(raw["event_id"], raw["reference_id"], raw["title"],
                 start.astimezone(JST).isoformat(), end.astimezone(JST).isoformat())


def _matching(state: State, events: tuple[Event, ...]) -> tuple[Event, ...]:
    result = []
    for event in events:
        start = datetime.fromisoformat(event.start_jst)
        if state.target_date_jst and start.date().isoformat() != state.target_date_jst:
            continue
        if state.time_filter == "午前" and start.hour >= 12:
            continue
        if state.time_filter == "午後" and start.hour < 12:
            continue
        result.append(event)
    return tuple(result)


def _inferred(state: State) -> tuple[Company, ...]:
    names = dict.fromkeys(name for event in _matching(state, state.event_refs)
                          for name in company_names(event.title))
    return tuple(Company(name, "calendar_event_title", "inferred") for name in list(names)[:10])


class Store:
    def __init__(self, max_lanes: int = 512) -> None:
        self._lock = threading.Lock()
        self._entries: OrderedDict[Lane, _Entry] = OrderedDict()
        self._turn = 0
        self._max_lanes = max_lanes

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def begin(self, lane: Lane, received_at: datetime, text: str = "") -> tuple[Ticket, State]:
        with self._lock:
            entry = self._entries.get(lane)
            previous = entry.state if entry else State()
            self._turn += 1
            ticket = Ticket(lane, self._turn, previous.version, received_at)
            restricted = is_restricted(text)
            current = replace(previous, contains_restricted=True) if restricted else previous
            explicit_company = _company_update(text)
            day, period = _calendar_scope(text)
            if day is not None:
                current = replace(current, target_date_jst=None, time_filter=None, event_refs=(),
                                  company_candidates=(), contains_restricted=restricted)
            elif period is not None:
                current = replace(current, time_filter=None, company_candidates=tuple(
                    company for company in current.company_candidates if company.confidence == "confirmed"
                ))
            if explicit_company:
                current = replace(current, company_candidates=())
            version = previous.version + int(current != previous)
            self._entries[lane] = _Entry(
                replace(current, turn=ticket.turn, version=version), ticket, explicit_company=explicit_company
            )
            self._entries.move_to_end(lane)
            while len(self._entries) > self._max_lanes:
                self._entries.popitem(last=False)
            return ticket, previous

    def snapshot(self, lane: Lane) -> State:
        with self._lock:
            entry = self._entries.get(lane)
            return entry.state if entry else State()

    def apply_user(self, ticket: Ticket, patch: Mapping[str, object]) -> bool:
        if not patch or set(patch) - _USER_FIELDS:
            return False
        target = patch.get("target_date_jst")
        if target is not None:
            try:
                if not isinstance(target, str) or date.fromisoformat(target).isoformat() != target:
                    return False
            except ValueError:
                return False
        if patch.get("time_filter") not in (None, "午前", "午後"):
            return False
        candidates = patch.get("company_candidates", ())
        if not isinstance(candidates, tuple) or len(candidates) > 10 or any(
            not isinstance(item, Company) or item.source != "user" or item.confidence != "confirmed"
            or item.name not in company_names(item.name) for item in candidates
        ):
            return False
        with self._lock:
            entry = self._entries.get(ticket.lane)
            if entry is None or entry.ticket != ticket:
                return False
            old = entry.state
            state = replace(old, **patch, version=old.version + 1)
            date_changed = state.target_date_jst != old.target_date_jst
            if date_changed:
                if "time_filter" not in patch:
                    state = replace(state, time_filter=None)
                if "company_candidates" not in patch:
                    state = replace(state, company_candidates=())
            events = entry.events if entry.events is not None else (() if date_changed else old.event_refs)
            state = replace(state, event_refs=_matching(state, events))
            if "company_candidates" in patch:
                entry.explicit_company = True
            elif not any(item.confidence == "confirmed" for item in state.company_candidates):
                state = replace(state, company_candidates=_inferred(state))
            entry.state = state
            return True

    def apply_events(self, ticket: Ticket, rows: object) -> bool:
        if not isinstance(rows, list) or len(rows) > 100:
            return False
        events = tuple(_event(row) for row in rows)
        if any(event is None for event in events):
            return False
        with self._lock:
            entry = self._entries.get(ticket.lane)
            if entry is None or entry.ticket != ticket:
                return False
            old = entry.state
            entry.events = tuple(event for event in events if event is not None)
            state = replace(old, event_refs=_matching(old, entry.events),
                            version=old.version + 1)
            if not entry.explicit_company and not any(
                item.confidence == "confirmed" for item in state.company_candidates
            ):
                state = replace(state, company_candidates=_inferred(state))
            entry.state = state
            return True


def supplements(state: State, text: str, target: str) -> str | None:
    lines = []
    if target in ("jev", "calendar"):
        day, period = _calendar_scope(text)
        if state.target_date_jst and day is None:
            lines.append(f"対象日 (JST): {state.target_date_jst}")
        if state.time_filter and day is None and period is None:
            lines.append(f"時間帯: {state.time_filter}")
    if target == "jev" and can_use_prior_company(text) and state.company_candidates:
        lines.append("会社参照: " + ("候補複数" if len(state.company_candidates) > 1 else "候補1件"))
    if target == "researcher" and can_use_prior_company(text) and len(state.company_candidates) == 1:
        lines.append(f"公開社名: {state.company_candidates[0].name}")
    return "\n".join(lines) or None
