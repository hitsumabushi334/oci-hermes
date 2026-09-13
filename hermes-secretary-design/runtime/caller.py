"""Resolve the calling Hermes profile from tagged 0.21.2 dispatch context.

Evidence: ``NousResearch/hermes-agent`` tag ``v2026.9.11``
(commit ``939e45c91d751fadd94dcd1b873ac3cb44846213``), fetched 2026-09-13.

Handler kwargs (only these two are profile-dispatch identity):

* https://github.com/NousResearch/hermes-agent/blob/v2026.9.11/model_tools.py#L808
  ``dispatch_kwargs = {"task_id": ids.task_id, "session_id": ids.session_id}``
* https://github.com/NousResearch/hermes-agent/blob/v2026.9.11/model_tools.py#L821
  ``registry.dispatch(..., **dispatch_kwargs)``
* https://github.com/NousResearch/hermes-agent/blob/v2026.9.11/tools/registry.py#L822
  ``entry.handler(args, **kwargs)``

ContextVar home override (no ``os.environ``):

* https://github.com/NousResearch/hermes-agent/blob/v2026.9.11/hermes_constants.py#L17
  ``_HERMES_HOME_OVERRIDE`` ContextVar
* https://github.com/NousResearch/hermes-agent/blob/v2026.9.11/hermes_constants.py#L25-L28
  ``set_hermes_home_override`` "Deliberately does not mutate os.environ"
* https://github.com/NousResearch/hermes-agent/blob/v2026.9.11/hermes_constants.py#L39-L42
  ``get_hermes_home_override`` reads that ContextVar only
* https://github.com/NousResearch/hermes-agent/blob/v2026.9.11/hermes_constants.py#L209-L225
  ``profile_name_for_home`` maps the path to a profile id
* https://github.com/NousResearch/hermes-agent/blob/v2026.9.11/tools/registry.py#L244-L259
  ``check_fn_cache_scope`` uses the same pair as multiplex identity

Rejected as authorization (os.environ fallback):

* https://github.com/NousResearch/hermes-agent/blob/v2026.9.11/gateway/session_context.py#L173-L179
  ``get_session_env``: ContextVar if set, else ``os.getenv``
* ``HERMES_SESSION_PROFILE`` is in that module's var map (line 45) but is not used here.

``HERMES_PROFILE`` / ``HERMES_BOT_NAME`` are never authorization sources.
Missing dispatch ids, missing home override, or profile id ``default`` is deny.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Callable

PROFILE_ID_RE = __import__("re").compile(r"^[a-z][a-z0-9_]{0,47}$")


class CallerResolutionError(RuntimeError):
    """Caller identity could not be established from Hermes dispatch context."""


CallerResolver = Callable[[Mapping[str, Any]], str]


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    return ""


def dispatch_ids(kwargs: Mapping[str, Any]) -> tuple[str, str]:
    session_id = _text(kwargs.get("session_id"))
    task_id = _text(kwargs.get("task_id"))
    return session_id, task_id


def _profile_from_home_override() -> str | None:
    """Read the multiplex ContextVar home override. No os.environ fallback."""
    try:
        from hermes_constants import get_hermes_home_override, profile_name_for_home
    except Exception:
        return None
    override = get_hermes_home_override()
    if not override:
        return None
    name = profile_name_for_home(override)
    if not name or name == "default":
        return None
    return _text(name) or None


def resolve_caller_profile(
    kwargs: Mapping[str, Any],
    *,
    resolver: CallerResolver | None = None,
) -> str:
    """Return the calling profile id or raise ``CallerResolutionError``.

    Resolution order:

    1. Handler must receive ``session_id`` and/or ``task_id`` (Hermes dispatch).
    2. Injected resolver (tests / host-supplied mapping of those ids).
    3. ``get_hermes_home_override`` + ``profile_name_for_home`` (tagged ContextVar).

    Anything else is deny.
    """
    session_id, task_id = dispatch_ids(kwargs)
    if not session_id and not task_id:
        raise CallerResolutionError(
            "caller profile could not be resolved: missing session_id/task_id"
        )
    if resolver is not None:
        caller = _text(resolver(kwargs))
    else:
        caller = _profile_from_home_override()
    if not caller or not PROFILE_ID_RE.fullmatch(caller):
        raise CallerResolutionError(
            "caller profile could not be resolved from Hermes session context"
        )
    return caller
