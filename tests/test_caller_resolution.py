from __future__ import annotations

import types

import pytest

from runtime.caller import CallerResolutionError, resolve_caller_profile


def test_missing_dispatch_ids_are_denied_even_if_profile_env_is_set(monkeypatch) -> None:
    monkeypatch.setenv("HERMES_PROFILE", "general")
    monkeypatch.setenv("HERMES_SESSION_PROFILE", "general")
    with pytest.raises(CallerResolutionError, match="missing session_id/task_id"):
        resolve_caller_profile({})


def test_session_profile_env_is_not_an_authorization_source(monkeypatch) -> None:
    monkeypatch.setenv("HERMES_SESSION_PROFILE", "general")
    monkeypatch.setenv("HERMES_SESSION_ID", "sess-1")
    with pytest.raises(CallerResolutionError, match="could not be resolved"):
        resolve_caller_profile({"session_id": "sess-1", "task_id": "task-1"})


def test_injected_resolver_is_used_when_dispatch_ids_present() -> None:
    caller = resolve_caller_profile(
        {"session_id": "sess-1", "task_id": "task-1"},
        resolver=lambda kwargs: "calendar",
    )
    assert caller == "calendar"


def test_contextvar_home_override_resolves_named_profile(monkeypatch) -> None:
    fake = types.ModuleType("hermes_constants")
    fake.get_hermes_home_override = lambda: "/home/oci/.hermes/profiles/general"
    fake.profile_name_for_home = lambda path: "general"
    monkeypatch.setitem(__import__("sys").modules, "hermes_constants", fake)
    assert (
        resolve_caller_profile({"session_id": "sess-1", "task_id": "task-1"})
        == "general"
    )


def test_default_hermes_home_is_not_an_oci_caller(monkeypatch) -> None:
    fake = types.ModuleType("hermes_constants")
    fake.get_hermes_home_override = lambda: "/home/oci/.hermes"
    fake.profile_name_for_home = lambda path: "default"
    monkeypatch.setitem(__import__("sys").modules, "hermes_constants", fake)
    with pytest.raises(CallerResolutionError, match="could not be resolved"):
        resolve_caller_profile({"session_id": "sess-1", "task_id": "task-1"})
