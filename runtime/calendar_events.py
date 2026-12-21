from __future__ import annotations

import json
import os
import stat
from collections.abc import Mapping
from pathlib import Path

EVENT_FILE = "HERMES_ROUTER_TOOL_EVENT_FILE"
JOB_ID = "HERMES_ROUTER_JOB_ID"
MAX_BYTES = 512 * 1024
READ_TOOLS = frozenset({"calendar_list_events", "calendar_get_event", "calendar_resolve_reference"})
_FIELDS = {
    "event_id": "external_event_id",
    "reference_id": "reference_id",
    "title": "summary",
    "start_jst": "start_at",
    "end_jst": "end_at",
}


def write_event(tool: str, result: Mapping[str, object]) -> None:
    path, job = os.getenv(EVENT_FILE), os.getenv(JOB_ID)
    items = result.get("items")
    if not path or not job or tool not in READ_TOOLS or result.get("status") != "completed":
        return
    if not isinstance(items, (list, tuple)) or len(items) > 100:
        return
    events = []
    for item in items:
        if not isinstance(item, Mapping):
            return
        row = {key: item.get(field) for key, field in _FIELDS.items()}
        if any(
            not isinstance(value, str) or not value.strip() or len(value) > 300
            for key, value in row.items() if key != "reference_id" or value is not None
        ):
            return
        events.append(row)
    data = (json.dumps({"job_id": job, "tool": tool, "events": events}, ensure_ascii=False) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        info = os.fstat(fd)
        if (stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_uid == getattr(os, "geteuid", lambda: info.st_uid)()
                and info.st_size + len(data) <= MAX_BYTES):
            os.write(fd, data)
    finally:
        os.close(fd)


def read_events(path: Path, job: str) -> list[dict[str, object]] | None:
    with path.open("rb") as source:
        data = source.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return None
    rows: list[dict[str, object]] | None = None
    seen_list = False
    details: dict[str, dict[str, object]] = {}
    for line in data.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            return None
        if not isinstance(event, dict) or event.get("job_id") != job:
            return None
        tool = event.get("tool")
        if not isinstance(tool, str) or tool not in READ_TOOLS:
            return None
        items = event.get("events")
        if not isinstance(items, list) or len(items) > 100 or not all(isinstance(row, dict) for row in items):
            return None
        if tool == "calendar_list_events":
            rows = items
            seen_list = True
            details.clear()
        elif len(items) == 1:
            event_id = items[0].get("event_id")
            if not isinstance(event_id, str) or not event_id:
                return None
            details[event_id] = items[0]
        elif not seen_list and not details:
            rows = items
    return list(details.values()) if details else rows
