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


def _plane(tmp_path):
    from runtime.control_plane import ControlPlane

    spool = tmp_path / "spool"
    spool.mkdir()
    return ControlPlane(audit_db=tmp_path / "audit.db", registry_spool=spool), spool


def test_ops_restart_candidate_repreviews_in_separate_control_plane(monkeypatch, tmp_path) -> None:
    from runtime.registry_applier import DEFAULT_RESTART_UNIT

    plugin = _load(monkeypatch)
    ops_plane, spool = _plane(tmp_path)
    plugin.set_control_plane(ops_plane)
    context = Context()
    plugin.register(context)
    result = json.loads(context.entries["ops_restart_request"]["handler"]({"reason": "  reload config  "}))

    assert result["candidate"] == {
        "action": "restart_service",
        "unit": DEFAULT_RESTART_UNIT,
        "reason": "reload config",
    }
    (tmp_path / "admin").mkdir()
    admin_plane, _ = _plane(tmp_path / "admin")
    preview = admin_plane.preview("gateway", result["candidate"])
    assert preview["plan_id"] == result["plan_id"]
    assert preview["candidate_hash"] == result["plan_hash"]
    assert list(spool.iterdir()) == []


def test_ops_registers_read_only_observability_and_restart_request(monkeypatch, tmp_path) -> None:
    plugin = _load(monkeypatch)
    context = Context()
    plugin.register(context)
    assert {"ops_health", "ops_metrics", "ops_logs", "ops_runbook", "ops_restart_request"} <= set(context.entries)
    plane, spool = _plane(tmp_path)
    applied = []
    monkeypatch.setattr(plane, "apply", lambda *a, **k: applied.append((a, k)))
    plugin.set_control_plane(plane)
    result = json.loads(context.entries["ops_restart_request"]["handler"]({"reason": "reload config"}))
    assert result["status"] == "pending_approval"
    assert result["success"] is True
    assert result["plan_id"].startswith("plan_")
    assert result["plan_hash"].startswith("sha256:")
    assert "bot_admin approval required" in result["note"]
    assert "systemctl" not in result
    # Preview only: never applied, nothing queued for the privileged applier.
    assert applied == []
    assert list(spool.iterdir()) == []


def test_ops_restart_request_rejects_default_profile_restart(monkeypatch, tmp_path) -> None:
    plugin = _load(monkeypatch)
    context = Context()
    plugin.register(context)
    plugin.set_control_plane(_plane(tmp_path)[0])
    result = json.loads(context.entries["ops_restart_request"]["handler"]({"profile": "default"}))
    assert result["status"] == "denied"


def test_ops_restart_status_reads_applier_result_record(monkeypatch, tmp_path) -> None:
    plugin = _load(monkeypatch)
    context = Context()
    plugin.register(context)
    plane, spool = _plane(tmp_path)
    plugin.set_control_plane(plane)
    handler = context.entries["ops_restart_status"]["handler"]
    request_id = "req_1234567890_0123456789ab"
    assert json.loads(handler({"request_id": request_id}))["status"] == "denied"
    (spool / f"{request_id}.json").write_text("{}", encoding="utf-8")
    assert json.loads(handler({"request_id": request_id}))["status"] == "queued"
    (spool / f"{request_id}.result.json").write_text(json.dumps({"status": "applied"}), encoding="utf-8")
    result = json.loads(handler({"request_id": request_id}))
    assert result["status"] == "applied"
    assert result["result"] == {"status": "applied"}


def test_ops_rejects_raw_command_input(monkeypatch) -> None:
    plugin = _load(monkeypatch)
    context = Context()
    plugin.register(context)
    result = json.loads(context.entries["ops_restart_request"]["handler"]({"reason": "x", "command": "systemctl reboot"}))
    assert result["status"] == "denied"
