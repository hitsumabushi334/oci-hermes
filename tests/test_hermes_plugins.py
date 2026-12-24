from __future__ import annotations

import json
import sys
import types

from _support import REPO_ROOT, prepend_path, prepend_tool_path
from _support import load_plugin as _load_plugin

prepend_path(REPO_ROOT)
prepend_tool_path("Calendar-agent")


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
        "calendar_resolve_reference",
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


def test_calendar_schemas_tell_the_model_which_arguments_to_send(monkeypatch, tmp_path) -> None:
    _install_registry_helpers(monkeypatch)
    monkeypatch.setenv("CALENDAR_PROVIDER", "fake")
    monkeypatch.setenv("CALENDAR_REFERENCE_DB", str(tmp_path / "references.db"))
    monkeypatch.setenv("CALENDAR_OWNER_ID", "discord:user-1")
    context = _Context()
    _load_plugin("secretary_calendar").register(context)

    # Hermes sends the model only schema["parameters"]; anything beside it is dropped.
    parameters = {name: entry["schema"].get("parameters", {}) for name, entry in context.entries.items()}
    assert {name: sorted(schema.get("properties", {})) for name, schema in parameters.items()} == {
        "calendar_list_events": ["calendar_id", "page_size", "page_token", "query"],
        "calendar_get_event": ["external_event_id", "reference_id"],
        "calendar_resolve_reference": ["operation_type", "reference_id", "relation"],
        "calendar_create_event": [
            "calendar_id", "end_at", "has_future_occurrences", "is_all_day", "operation_id",
            "recurring_parent_id", "source_profile_id", "start_at", "summary", "timezone",
        ],
        "calendar_update_event": ["operation_id", "patch", "reference_id"],
        "calendar_delete_event": ["operation_id", "reference_id"],
    }
    assert all(entry["schema"]["description"] for entry in context.entries.values())

    values = {
        "calendar_id": "user@example.com",
        "summary": "新年会",
        "start_at": "2027-01-06T14:00:00+09:00",
        "end_at": "2027-01-06T15:00:00+09:00",
        "timezone": "Asia/Tokyo",
    }
    arguments = {name: values[name] for name in parameters["calendar_create_event"]["required"]}
    result = json.loads(context.entries["calendar_create_event"]["handler"](arguments))
    assert result["status"] == "completed"


def test_bridge_plugin_is_fail_closed_without_session_ids(monkeypatch) -> None:
    _install_registry_helpers(monkeypatch)
    monkeypatch.setenv("HERMES_PROFILE", "general")
    plugin = _load_plugin("secretary_bridge")
    plugin.set_caller_resolver(None)
    context = _Context()
    plugin.register(context)

    result = json.loads(
        context.entries["message_specialist"]["handler"](
            {"target": "calendar", "message": "x"}
        )
    )
    assert "error" in result
    assert "session_id" in result["error"]
    assert result.get("audit", {}).get("decision") == "deny"


def test_bridge_plugin_is_fail_closed_for_unallowed_targets(monkeypatch) -> None:
    _install_registry_helpers(monkeypatch)
    plugin = _load_plugin("secretary_bridge")
    plugin.set_caller_resolver(lambda kwargs: "discussion")
    context = _Context()
    plugin.register(context)

    result = json.loads(
        context.entries["message_specialist"]["handler"](
            {"target": "calendar", "message": "x"},
            session_id="session-discussion",
            task_id="task-1",
        )
    )
    assert "error" in result
    rejected_transport = json.loads(
        context.entries["message_specialist"]["handler"](
            {"target": "calendar", "message": "x", "base_url": "http://evil"},
            session_id="session-discussion",
            task_id="task-1",
        )
    )
    assert "URL" in rejected_transport["error"]


def test_bridge_plugin_registers_message_specialist_and_delivers(monkeypatch) -> None:
    _install_registry_helpers(monkeypatch)
    calls: list[tuple[str, str, str | None]] = []

    def fake_send(self, *, target: str, message: str, classification=None, conversation_hint=None):
        calls.append((target, message, self.caller_profile_id))
        return {"success": True, "target": target, "status": "completed", "output": message}

    monkeypatch.setattr("runtime.router.SpecialistMessenger.send", fake_send)
    plugin = _load_plugin("secretary_bridge")
    plugin.set_caller_resolver(lambda kwargs: "general")
    context = _Context()
    plugin.register(context)

    result = json.loads(
        context.entries["message_specialist"]["handler"](
            {"target": "researcher", "message": "research this"},
            session_id="session-general",
            task_id="task-1",
        )
    )

    assert result["success"] is True
    assert calls == [("researcher", "research this", "general")]
    assert context.entries["message_specialist"]["schema"]["name"] == "message_specialist"
    assert context.entries["message_specialist"]["schema"]["parameters"]["required"] == [
        "target",
        "message",
    ]
