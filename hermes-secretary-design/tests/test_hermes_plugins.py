from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

DESIGN_ROOT = Path(__file__).parents[1]
CALENDAR_ROOT = DESIGN_ROOT.parents[0] / "tools" / "Calendar-agent"
sys.path.insert(0, str(DESIGN_ROOT))
sys.path.insert(0, str(CALENDAR_ROOT))


def _load_plugin(name: str):
    plugin_dir = DESIGN_ROOT / "plugins" / name
    spec = importlib.util.spec_from_file_location(
        f"test_{name}",
        plugin_dir / "__init__.py",
        submodule_search_locations=[str(plugin_dir)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _install_registry_helpers(monkeypatch) -> None:
    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **kwargs: json.dumps(
        data if data is not None else kwargs, ensure_ascii=False
    )
    registry.tool_error = lambda message, **extra: json.dumps(
        {"error": str(message), **extra}, ensure_ascii=False
    )
    tools_package = types.ModuleType("tools")
    tools_package.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools_package)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)


class _Context:
    def __init__(self) -> None:
        self.entries: dict[str, dict] = {}

    def register_tool(self, **kwargs) -> None:
        self.entries[kwargs["name"]] = kwargs


def test_calendar_plugin_registers_and_delegates_to_existing_toolset(monkeypatch, tmp_path) -> None:
    _install_registry_helpers(monkeypatch)
    monkeypatch.setenv("CALENDAR_PROVIDER", "fake")
    monkeypatch.setenv("CALENDAR_REFERENCE_DB", str(tmp_path / "references.db"))
    monkeypatch.setenv("CALENDAR_OWNER_ID", "discord:user-1")

    plugin = _load_plugin("secretary_calendar")
    context = _Context()
    plugin.register(context)

    assert set(context.entries) == {
        "calendar_list_events",
        "calendar_get_event",
        "calendar_create_event",
        "calendar_update_event",
        "calendar_delete_event",
    }
    result = json.loads(
        context.entries["calendar_list_events"]["handler"](
            {"query": None}, session_id="session-1"
        )
    )
    assert result["status"] == "completed"


def test_invoke_plugin_is_fail_closed_for_unallowed_profiles(monkeypatch) -> None:
    _install_registry_helpers(monkeypatch)
    monkeypatch.setenv("HERMES_ALLOWED_TARGET_PROFILES", "calendar")

    plugin = _load_plugin("secretary_invoke")
    context = _Context()
    plugin.register(context)

    result = json.loads(
        context.entries["invoke_profile"]["handler"](
            {"profile_id": "mail", "task": "x"}, session_id="session-1"
        )
    )
    assert "error" in result


def test_invoke_plugin_allows_researcher_profile(monkeypatch) -> None:
    _install_registry_helpers(monkeypatch)
    monkeypatch.setenv("HERMES_ALLOWED_TARGET_PROFILES", "calendar,researcher")
    calls: list[str] = []

    def fake_invoke(self, *, profile_id: str, task: str, session_key: str | None = None):
        calls.append(profile_id)
        return {"success": True, "profile_id": profile_id, "output": task}

    monkeypatch.setattr("runtime.router.ProfileInvoker.invoke", fake_invoke)
    plugin = _load_plugin("secretary_invoke")
    context = _Context()
    plugin.register(context)

    result = json.loads(
        context.entries["invoke_profile"]["handler"](
            {"profile_id": "researcher", "task": "research this"}, session_id="session-1"
        )
    )

    assert result["success"] is True
    assert calls == ["researcher"]