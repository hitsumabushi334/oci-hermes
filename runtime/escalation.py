from __future__ import annotations

import json
import os
import re
import stat
import tempfile
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from runtime.caller import CallerResolutionError, resolve_caller_profile
from runtime.redact import contains_secret_text

TOOL = "escalate_to_general"
TOOLSET = "secretary_escalation"
_MARKER = re.compile(r"^\[router_turn:([a-f0-9]{32})\]\n")
_LOCK = threading.Lock()
# Hermes keeps the dispatch task id through compression, even when the session id rotates.
_BOUND: dict[str, Path] = {}


def _lease_directory(home: str | None = None) -> Path:
    try:
        from hermes_constants import get_default_hermes_root
    except ImportError:
        pass
    else:
        return get_default_hermes_root(home=home) / "router-turns"

    configured = home or os.environ.get("HERMES_HOME")
    if configured:
        root = Path(configured).expanduser()
        if root.parent.name == "profiles":
            root = root.parent.parent
        return root / "router-turns"
    uid = getattr(os, "geteuid", lambda: "")()
    return Path(tempfile.gettempdir()) / f"oci-hermes-router-turns-{uid}"


def _private_directory(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and (
        os.name == "nt" or (info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
    )


@contextmanager
def routed_turn(*, target: str, user_id: str | None = None, home: str | None = None):
    token = uuid4().hex
    directory = _lease_directory(home)
    directory.mkdir(mode=0o700, exist_ok=True)
    if not _private_directory(directory):
        raise OSError("Router turn directory is not private")
    path = directory / token
    path.mkdir(mode=0o700)
    try:
        (path / "pending").write_text(
            json.dumps({"target": target, "user_id": user_id}), encoding="utf-8"
        )
        yield f"[router_turn:{token}]\n"
    finally:
        (path / "pending").unlink(missing_ok=True)
        (path / "active").unlink(missing_ok=True)
        path.rmdir()


def bind_routed_turn(*, session_id="", task_id="", user_message=None, platform="", **_):
    if not isinstance(task_id, str) or not task_id:
        return
    if isinstance(user_message, list):
        user_message = next((
            part.get("text") for part in user_message
            if isinstance(part, Mapping) and part.get("type") == "text"
        ), None)
    with _LOCK:
        _BOUND.pop(task_id, None)
        match = _MARKER.match(user_message) if platform == "cli" and isinstance(user_message, str) else None
        if match is None:
            return
        directory = _lease_directory()
        path = directory / match[1]
        if not _private_directory(directory) or not _private_directory(path):
            return
        try:
            profile = resolve_caller_profile({"session_id": session_id})
            lease = json.loads((path / "pending").read_text(encoding="utf-8"))
            if not isinstance(lease, dict) or lease.get("target") != profile:
                return
            (path / "pending").rename(path / "active")
        except (CallerResolutionError, OSError, ValueError):
            return
        _BOUND[task_id] = path / "active"


def clear_routed_turn(*, task_id="", **_):
    with _LOCK:
        _BOUND.pop(task_id, None)


def active_routed_turn(task_id: str) -> dict:
    with _LOCK:
        path = _BOUND.get(task_id)
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


@dataclass(frozen=True)
class Escalation:
    reason: str
    context: str

    @classmethod
    def parse(cls, fields: Mapping) -> Escalation | None:
        reason, context = fields.get("reason"), fields.get("context", "")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            return None
        if not isinstance(context, str) or len(context) > 1500:
            return None
        if contains_secret_text(reason + "\n" + context):
            return None
        return cls(reason.strip(), context.strip())

    @classmethod
    def from_event(cls, event: Mapping) -> Escalation | None:
        if event.get("type") != "tool_result" or event.get("name") != TOOL or event.get("is_error"):
            return None
        output = event.get("output")
        if not isinstance(output, str):
            return None
        try:
            payload = json.loads(output)
        except ValueError:
            return None
        if not isinstance(payload, dict) or payload.get("status") != "escalation_requested":
            return None
        return cls.parse(payload)
