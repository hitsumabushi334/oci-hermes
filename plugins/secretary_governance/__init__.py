"""Hermes Secretary governance hooks (Hermes 0.22.4).

* ``post_approval_response`` (observer, return ignored upstream): append one
  audit event per approval decision to ``$SECRETARY_AUDIT_DIR/approvals.jsonl``
  in the ``schemas/audit-event.schema.json`` shape. The command is redacted and
  only the redacted text plus its sha256 are stored. Never raises.
* ``pre_tool_call``: veto Supermemory save tools whose arguments look like they
  carry secrets, using the upstream ``{"action": "block", "message": ...}``
  directive. Every other tool returns ``None`` immediately (no I/O), because a
  slow ``pre_tool_call`` hook fails closed for all tools upstream.

Upstream references (tag v0.22.4, 4d043038): hermes_cli/plugins.py VALID_HOOKS
and ``_get_pre_tool_call_directive_details``; tools/approval.py,
tools/approval_prompt.py, tools/approval_gateway_wait.py and
tools/approval_smart.py call ``approval_context._fire_approval_hook(
"post_approval_response", ...)``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from runtime.redact import contains_secret_text, redact_text

logger = logging.getLogger(__name__)

# Must stay under ProtectSystem-writable state (install.sh + unit ReadWritePaths).
DEFAULT_AUDIT_DIR = "/var/lib/hermes-secretary/control-plane/audit"
AUDIT_FILE_NAME = "approvals.jsonl"
# Kebab-case names are registered by hermes-supermemory; snake_case are aliases.
MEMORY_WRITE_TOOLS = frozenset({"supermemory-save", "supermemory_store"})
BLOCK_MESSAGE = (
    "BLOCKED by secretary_governance: this memory looks like it contains a credential "
    "(API key, token, password or private key). Shared memory must never store secrets; "
    "save a description without the secret value instead."
)
_MAX_COMMAND_CHARS = 512

# Keyword assignment pattern shared with plugins/secretary_ops `_REDACTION`,
# widened to compound keys (access_token, client_secret, ...) and JSON quoting.
_KEYWORDS = (
    r"authorization|cookie|token|secret|passw(?:or)?d|api[_-]?key|access[_-]?key|private[_-]?key"
)
_ASSIGNMENT = re.compile(
    rf"(?i)([a-z0-9_-]*(?:{_KEYWORDS})[a-z0-9_-]*[\"']?\s*[:=]\s*[\"']?)([^\s\"',;]{{6,}})"
)
_TOKEN_PATTERNS = (
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    # Compact JWS/JWT (header.payload.signature); standalone tokens lack key=
    # assignment form, so they need an explicit pattern.
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
)
_ALLOW_CHOICES = frozenset({"once", "session", "always", "approve", "approved", "smart_approve"})
_CANCELLED_CHOICES = frozenset({"cancelled", "canceled"})
# Upstream system-generated outcomes (not a human click).
_SYSTEM_CHOICES = frozenset({"timeout", "cancelled", "canceled", "notify_failed"})
_write_lock = threading.Lock()


def contains_secret(text: str) -> bool:
    """Return True when *text* looks like it carries a credential."""
    if not text:
        return False
    if contains_secret_text(text) or _ASSIGNMENT.search(text):
        return True
    return any(pattern.search(text) for pattern in _TOKEN_PATTERNS)


def redact(text: str) -> str:
    """Redact credentials (upstream redactor when available, then local patterns)."""
    value = str(text or "")
    try:
        from agent.redact import redact_sensitive_text

        value = redact_sensitive_text(value, force=True)
    except Exception as exc:  # noqa: BLE001 - upstream redactor is optional here
        logger.debug("secretary_governance: upstream redactor unavailable: %s", exc)
    # The shared redactor always runs, so audits never depend on the upstream one.
    value = redact_text(value)
    for pattern in _TOKEN_PATTERNS:
        value = pattern.sub("[REDACTED]", value)
    return _ASSIGNMENT.sub(r"\1[REDACTED]", value)


def decision_for_choice(choice: Any) -> str:
    """Map an upstream approval ``choice`` to an audit decision; unknown is DENY."""
    normalized = str(choice or "").strip().lower()
    if normalized in _ALLOW_CHOICES:
        return "ALLOW"
    if normalized in _CANCELLED_CHOICES:
        return "CANCELLED"
    return "DENY"


def _profile_label() -> str:
    """Audit label only (never authorization): the multiplex home override."""
    try:
        from hermes_constants import get_hermes_home_override, profile_name_for_home

        override = get_hermes_home_override()
        if override:
            name = str(profile_name_for_home(override) or "").strip()
            if name:
                return name
    except Exception as exc:  # noqa: BLE001 - audit label must never break the hook
        logger.debug("secretary_governance: profile label unavailable: %s", exc)
    return "unknown"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _build_event(kwargs: dict[str, Any]) -> dict[str, Any]:
    command = redact(_text(kwargs.get("command")))
    choice = _text(kwargs.get("choice")) or "unknown"
    decided_by = _text(kwargs.get("decided_by"))
    surface = _text(kwargs.get("surface")) or "unknown"
    pattern_keys = kwargs.get("pattern_keys")
    keys = [str(key) for key in pattern_keys] if isinstance(pattern_keys, (list, tuple)) else []
    event_id = f"aud_{uuid.uuid4().hex}"
    request_id = (
        _text(kwargs.get("tool_call_id"))
        or _text(kwargs.get("turn_id"))
        or _text(kwargs.get("session_key"))
        or event_id
    )
    automated = (
        decided_by == "aux_llm"
        or choice.startswith("smart_")
        or choice.strip().lower() in _SYSTEM_CHOICES
    )
    return {
        "event_id": event_id,
        "event_version": 1,
        "occurred_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "request_id": request_id,
        "actor": {
            "type": "system" if automated else "user",
            "id": decided_by or (choice.strip().lower() if automated else "human") or "system",
        },
        "action": "APPROVAL_RESPONSE",
        "target": f"approval:{_text(kwargs.get('pattern_key')) or 'unknown'}",
        "decision": decision_for_choice(choice),
        "config_version": None,
        "config_hash": None,
        "metadata": {
            "command_redacted": command[:_MAX_COMMAND_CHARS],
            "command_sha256": hashlib.sha256(command.encode("utf-8")).hexdigest(),
            "choice": choice,
            "decided_by": decided_by,
            "surface": surface,
            "session_key": _text(kwargs.get("session_key")),
            "profile": _profile_label(),
            "pattern_keys": ",".join(keys),
        },
    }


def _append(event: dict[str, Any]) -> None:
    directory = Path(os.environ.get("SECRETARY_AUDIT_DIR") or DEFAULT_AUDIT_DIR)
    directory.mkdir(mode=0o750, parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _write_lock:
        fd = os.open(directory / AUDIT_FILE_NAME, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(line)


def post_approval_response(**kwargs: Any) -> None:
    """Observer hook: record one approval decision. Never raises."""
    try:
        _append(_build_event(kwargs))
    except Exception as exc:  # noqa: BLE001 - observer hooks must never raise
        logger.warning("secretary_governance: approval audit write failed: %s", exc)


def pre_tool_call(**kwargs: Any) -> dict[str, str] | None:
    """Block secret-looking Supermemory writes; ignore every other tool."""
    try:
        if kwargs.get("tool_name") not in MEMORY_WRITE_TOOLS:
            return None
        args = kwargs.get("args")
        payload = json.dumps(args if isinstance(args, dict) else {}, ensure_ascii=False, default=str)
        if contains_secret(payload):
            return {"action": "block", "message": BLOCK_MESSAGE}
    except Exception as exc:  # noqa: BLE001
        # Fail closed only for the memory write tools this hook guards.
        logger.warning("secretary_governance: memory secret guard failed: %s", exc)
        return {"action": "block", "message": BLOCK_MESSAGE}
    return None


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", pre_tool_call)
    ctx.register_hook("post_approval_response", post_approval_response)
