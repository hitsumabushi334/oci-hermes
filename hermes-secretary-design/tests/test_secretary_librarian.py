from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).parents[1]


def _load(monkeypatch, vault: Path):
    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **extra: json.dumps(data if data is not None else extra)
    registry.tool_error = lambda message, **extra: json.dumps({"error": str(message), **extra})
    tools = types.ModuleType("tools")
    tools.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)
    monkeypatch.setenv("OBSIDIAN_VAULT", str(vault))
    spec = importlib.util.spec_from_file_location(
        "secretary_librarian_test_plugin",
        ROOT / "plugins" / "secretary_librarian" / "__init__.py",
    )
    assert spec and spec.loader
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    return plugin


class Context:
    def __init__(self) -> None:
        self.entries = {}

    def register_tool(self, **kwargs) -> None:
        self.entries[kwargs["name"]] = kwargs


def test_librarian_note_crud_is_vault_scoped(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)
    context = Context()
    plugin.register(context)
    assert {"librarian_note_create", "librarian_note_read", "librarian_note_update", "librarian_note_delete"} <= set(context.entries)

    created = json.loads(context.entries["librarian_note_create"]["handler"]({"path": "notes/today.md", "content": "hello"}))
    assert created["success"] is True
    read = json.loads(context.entries["librarian_note_read"]["handler"]({"path": "notes/today.md"}))
    assert read["content"] == "hello"
    updated = json.loads(context.entries["librarian_note_update"]["handler"]({"path": "notes/today.md", "content": "updated"}))
    assert updated["success"] is True
    deleted = json.loads(context.entries["librarian_note_delete"]["handler"]({"path": "notes/today.md"}))
    assert deleted["success"] is True


def test_librarian_rejects_path_escape_and_sync_is_explicit_stub(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)
    context = Context()
    plugin.register(context)
    escaped = json.loads(context.entries["librarian_note_create"]["handler"]({"path": "../outside.md", "content": "x"}))
    assert escaped["status"] == "denied"
    sync = json.loads(context.entries["librarian_sync"]["handler"]({"action": "push"}))
    assert sync["status"] == "unimplemented_official_op"
    assert not (tmp_path.parent / "outside.md").exists()
