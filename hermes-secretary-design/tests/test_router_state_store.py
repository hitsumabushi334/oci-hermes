from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from test_router_sticky_handoff import (
    R,
    R_WEAK,
    _Harness,
    _isolated_router_state,  # noqa: F401  (autouse: keeps $HERMES_HOME out of these tests)
    _load_plugin,
)


def _route_once(harness: _Harness, text: str = "unique-router-marker"):
    harness.say(text, R)
    return next(iter(harness.plugin._THREADS.values()))


def test_restart_restores_sticky_target_and_turn(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRETARY_ROUTER_STATE_DB", str(tmp_path / "router.sqlite"))
    first = _Harness(_load_plugin())
    state = _route_once(first)
    assert state.current_target == "researcher"
    assert state.turn == 1

    fresh = _Harness(_load_plugin(), reset_state=False)
    fresh.plugin.default_messenger = first.plugin.default_messenger
    fresh.say("続けて", R_WEAK, 0.0)

    assert fresh.current_targets == ["researcher"]
    restored = next(iter(fresh.plugin._THREADS.values()))
    assert restored.current_target == "researcher"
    assert restored.turn == 2
    # Restart restores metadata only; prior transcript text is not rehydrated.
    assert all((entry.text or "") != "unique-router-marker" for entry in restored.transcript)


def test_expired_state_is_not_restored(tmp_path, monkeypatch):
    database = tmp_path / "router.sqlite"
    monkeypatch.setenv("SECRETARY_ROUTER_STATE_DB", str(database))
    first = _Harness(_load_plugin())
    _route_once(first)

    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE router_state SET updated_at = 1")

    fresh = _Harness(_load_plugin(), reset_state=False)
    fresh.plugin.default_messenger = first.plugin.default_messenger
    fresh.say("続けて", R_WEAK, 0.0)
    assert fresh.current_targets == [None]


def test_corrupt_database_is_quarantined_and_hook_continues(tmp_path, monkeypatch):
    database = tmp_path / "router.sqlite"
    database.write_bytes(b"not a sqlite database")
    monkeypatch.setenv("SECRETARY_ROUTER_STATE_DB", str(database))

    harness = _Harness(_load_plugin())
    assert harness.say("調べて", R) == {"action": "handled"}
    assert list(tmp_path.glob("router.sqlite.corrupt-*"))


def test_unknown_schema_version_is_quarantined_and_reset(tmp_path, monkeypatch):
    database = tmp_path / "router.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA user_version = 999")
    monkeypatch.setenv("SECRETARY_ROUTER_STATE_DB", str(database))

    harness = _Harness(_load_plugin())
    assert harness.say("調べて", R) == {"action": "handled"}
    assert list(tmp_path.glob("router.sqlite.corrupt-*"))


def test_transcript_text_is_never_persisted(tmp_path, monkeypatch):
    database = tmp_path / "router.sqlite"
    monkeypatch.setenv("SECRETARY_ROUTER_STATE_DB", str(database))
    marker = "UNIQUE_SECRET_ROUTER_TRANSCRIPT_MARKER"
    harness = _Harness(_load_plugin())
    _route_once(harness, marker)

    assert marker.encode() not in database.read_bytes()


def test_reset_state_clears_persisted_rows(tmp_path, monkeypatch):
    database = tmp_path / "router.sqlite"
    monkeypatch.setenv("SECRETARY_ROUTER_STATE_DB", str(database))
    harness = _Harness(_load_plugin())
    _route_once(harness)

    harness.plugin.configure(reset_state=True)
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM router_state").fetchone()[0] == 0


def test_sqlite_save_failure_does_not_break_routing(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRETARY_ROUTER_STATE_DB", str(tmp_path / "router.sqlite"))
    plugin = _load_plugin()
    harness = _Harness(plugin)

    class BrokenStore:
        def save(self, *args, **kwargs):
            raise sqlite3.OperationalError("disk I/O error")

    plugin._STATE_STORE = BrokenStore()
    assert harness.say("調べて", R) == {"action": "handled"}
    assert harness.jobs[-1].target == "researcher"
