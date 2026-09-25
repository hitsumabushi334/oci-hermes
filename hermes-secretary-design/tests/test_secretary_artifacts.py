from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).parents[1]


def _load(monkeypatch, root: Path):
    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **extra: json.dumps(data if data is not None else extra)
    registry.tool_error = lambda message, **extra: json.dumps({"error": str(message), **extra})
    tools = types.ModuleType("tools")
    tools.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)
    monkeypatch.setenv("ARTIFACT_ROOT", str(root))
    spec = importlib.util.spec_from_file_location(
        "secretary_artifacts_test_plugin", ROOT / "plugins" / "secretary_artifacts" / "__init__.py"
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


def test_artifact_register_and_resolve_stay_under_root(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)
    source = tmp_path / "reports" / "daily.txt"
    source.parent.mkdir()
    source.write_text("report", encoding="utf-8")
    context = Context()
    plugin.register(context)
    registered = json.loads(context.entries["artifact_register"]["handler"]({"path": "reports/daily.txt"}))
    assert registered["success"] is True
    resolved = json.loads(context.entries["artifact_resolve"]["handler"]({"artifact_id": registered["artifact_id"]}))
    assert resolved["artifact_id"] == registered["artifact_id"]
    escaped = json.loads(context.entries["artifact_register"]["handler"]({"path": "../secret.txt"}))
    assert escaped["status"] == "denied"


def test_artifact_resolve_rejects_absolute_path(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)
    context = Context()
    plugin.register(context)
    result = json.loads(context.entries["artifact_resolve"]["handler"]({"path": str(tmp_path / "x")}))
    assert result["status"] == "denied"


def test_artifact_registry_survives_plugin_reload(monkeypatch, tmp_path: Path) -> None:
    """Registry is persisted to SQLite, not an in-memory dict."""
    source = tmp_path / "reports" / "daily.txt"
    source.parent.mkdir()
    source.write_text("report", encoding="utf-8")

    first = _load(monkeypatch, tmp_path)
    context = Context()
    first.register(context)
    registered = json.loads(context.entries["artifact_register"]["handler"]({"path": "reports/daily.txt"}))
    assert registered["success"] is True
    artifact_id = registered["artifact_id"]

    # Simulate a fresh process by reloading the plugin module without touching the registry.
    second = _load(monkeypatch, tmp_path)
    context2 = Context()
    second.register(context2)
    resolved = json.loads(context2.entries["artifact_resolve"]["handler"]({"artifact_id": artifact_id}))
    assert resolved["success"] is True
    assert resolved["artifact_id"] == artifact_id
