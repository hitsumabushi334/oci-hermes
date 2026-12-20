"""Resolve the calling Hermes profile from tagged 1.0.0 dispatch context.

Evidence: ``NousResearch/hermes-agent`` tag ``v1.0.0``
(commit ``2e0157dd930767521e3f9ed1a7f61a7b59a0576d``).

Profile-dispatch identity uses ``task_id`` and ``session_id``:

* https://github.com/NousResearch/hermes-agent/blob/v1.0.0/tools/calls.py#L309-L354
  ``_execute_tool`` passes dispatch kwargs to ``registry.dispatch``
* https://github.com/NousResearch/hermes-agent/blob/v1.0.0/tools/registry.py#L1028-L1035
  ``entry.handler(args, **kwargs)``

ContextVar home override (no ``os.environ``):

* https://github.com/NousResearch/hermes-agent/blob/v1.0.0/hermes_constants.py#L31-L37
  ``set_hermes_home_override`` "Deliberately does not mutate os.environ"
* https://github.com/NousResearch/hermes-agent/blob/v1.0.0/hermes_constants.py#L56
  ``get_hermes_home_override`` reads the context-local runtime scope
* https://github.com/NousResearch/hermes-agent/blob/v1.0.0/hermes_constants.py#L376
  ``profile_name_for_home`` maps the path to a profile id (the root home maps to ``default``)
* https://github.com/NousResearch/hermes-agent/blob/v1.0.0/tools/registry.py#L279-L291
  ``check_fn_cache_scope`` keys multiplex identity on ``get_hermes_home_override``

Rejected as authorization (os.environ fallback):

* https://github.com/NousResearch/hermes-agent/blob/v1.0.0/gateway/session_context.py#L252-L257
  ``get_session_env``: ContextVar if set, else ``os.getenv``
* The General root-gateway check uses only ``bound_session_env``, which has no env fallback.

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


def is_root_general_turn(session_id: str) -> bool:
    """Identify an authenticated turn in this deployment's General root gateway."""
    if not session_id:
        return False
    try:
        from gateway.session_context import (
            bound_session_env,  # pyright: ignore[reportMissingImports]
        )
        from hermes_constants import (  # pyright: ignore[reportMissingImports]
            get_hermes_home,
            profile_name_for_home,
        )
    except ImportError:
        return False
    return (
        profile_name_for_home(get_hermes_home()) == "default"
        and bound_session_env("HERMES_SESSION_PROFILE") in ("", "default", "general")
        and bool(bound_session_env("HERMES_SESSION_PLATFORM"))
        and bound_session_env("HERMES_SESSION_ID") == session_id
        and bool(bound_session_env("HERMES_SESSION_ACTOR_ID"))
    )
