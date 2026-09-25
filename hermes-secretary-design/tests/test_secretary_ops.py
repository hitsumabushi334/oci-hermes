from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).parents[1]


def _load(monkeypatch):
    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **extra: json.dumps(data if data is not None else extra)
    registry.tool_error = lambda message, **extra: json.dumps({"error": str(message), **extra})
    tools = types.ModuleType("tools")
    tools.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)
    spec = importlib.util.spec_from_file_location(
        "secretary_ops_test_plugin", ROOT / "plugins" / "secretary_ops" / "__init__.py"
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


def test_ops_registers_read_only_observability_and_restart_request(monkeypatch) -> None:
    plugin = _load(monkeypatch)
    context = Context()
    plugin.register(context)
    assert {"ops_health", "ops_metrics", "ops_logs", "ops_runbook", "ops_restart_request"} <= set(context.entries)
    result = json.loads(context.entries["ops_restart_request"]["handler"]({"reason": "reload config"}))
    assert result["status"] == "queued"
    assert result["success"] is True
    assert "systemctl" not in result


def test_ops_rejects_raw_command_input(monkeypatch) -> None:
    plugin = _load(monkeypatch)
    context = Context()
    plugin.register(context)
    result = json.loads(context.entries["ops_restart_request"]["handler"]({"reason": "x", "command": "systemctl reboot"}))
    assert result["status"] == "denied"
