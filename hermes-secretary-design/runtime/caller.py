"""Resolve the calling Hermes profile from tagged 0.22.4 dispatch context.

Evidence: ``NousResearch/hermes-agent`` tag ``v0.22.4``
(commit ``4d04303818b61bf3aa09278af48356315515965b``), fetched 2026-10-23.

Handler kwargs (only these two are profile-dispatch identity; ``execute_code``
and other tools also receive non-identity ``enabled_tools`` / ``user_task``):

* https://github.com/NousResearch/hermes-agent/blob/v0.22.4/model_tools.py#L827
  ``dispatch_kwargs = {"task_id": ids.task_id, "session_id": ids.session_id}``
* https://github.com/NousResearch/hermes-agent/blob/v0.22.4/model_tools.py#L839
  ``registry.dispatch(..., **dispatch_kwargs)``
* https://github.com/NousResearch/hermes-agent/blob/v0.22.4/tools/registry.py#L960-L962
  ``entry.handler(args, **kwargs)``

ContextVar home override (no ``os.environ``):

* https://github.com/NousResearch/hermes-agent/blob/v0.22.4/hermes_constants.py#L18
  ``_HERMES_HOME_OVERRIDE`` ContextVar
* https://github.com/NousResearch/hermes-agent/blob/v0.22.4/hermes_constants.py#L26-L32
  ``set_hermes_home_override`` "Deliberately does not mutate os.environ"
* https://github.com/NousResearch/hermes-agent/blob/v0.22.4/hermes_constants.py#L40-L42
  ``get_hermes_home_override`` reads that ContextVar only
* https://github.com/NousResearch/hermes-agent/blob/v0.22.4/hermes_constants.py#L355-L378
  ``profile_name_for_home`` maps the path to a profile id (the root home maps to ``default``)
* https://github.com/NousResearch/hermes-agent/blob/v0.22.4/tools/registry.py#L298
  ``check_fn_cache_scope`` keys multiplex identity on ``get_hermes_home_override`` (0.22.4 no
  longer calls ``profile_name_for_home`` there)

Rejected as authorization (os.environ fallback):

* https://github.com/NousResearch/hermes-agent/blob/v0.22.4/gateway/session_context.py#L191-L197
  ``get_session_env``: ContextVar if set, else ``os.getenv``
* ``HERMES_SESSION_PROFILE`` is in that module's var map (line 45) but is not used here.

``HERMES_PROFILE`` / ``HERMES_BOT_NAME`` are never authorization sources.
Missing dispatch ids, missing home override, or profile id ``default`` is deny.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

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
