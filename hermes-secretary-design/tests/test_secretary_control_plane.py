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
        "secretary_control_plane_test_plugin", ROOT / "plugins" / "secretary_control_plane" / "__init__.py"
    )
    assert spec and spec.loader
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    plugin.set_caller_resolver(lambda _kwargs: "bot_admin")
    return plugin


def _dispatch(**payload: object) -> dict[str, object]:
    payload.setdefault("session_id", "session-bot-admin")
    payload.setdefault("task_id", "task-bot-admin")
    return payload


class Context:
    def __init__(self) -> None:
        self.entries = {}

    def register_tool(self, **kwargs) -> None:
        self.entries[kwargs["name"]] = kwargs


def test_control_plane_registers_typed_preview_and_apply_tools(monkeypatch) -> None:
    plugin = _load(monkeypatch)
    context = Context()
    plugin.register(context)
    expected = {
        "preview_bot", "apply_bot", "preview_profile", "apply_profile",
        "preview_tool", "apply_tool",
        "preview_model", "apply_model", "preview_cron", "apply_cron",
        "preview_gateway", "apply_gateway", "preview_screen", "apply_screen",
    }
    assert expected <= set(context.entries)
    # The placeholder `channel` op is gone; `discord_channel` is the real one.
    assert "preview_channel" not in context.entries
    assert "preview_discord_channel" in context.entries
    for name in expected:
        assert "command" not in context.entries[name]["schema"].get("properties", {})


def test_control_plane_apply_without_approval_fails_closed(monkeypatch, tmp_path: Path) -> None:
    import subprocess

    from runtime.approval_token import ApprovalService
    from runtime.control_plane import ControlPlane
    from runtime.official_ops import OfficialHermesOps

    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    audit_db = tmp_path / "audit.db"
    cp_home = tmp_path / "cp-home"
    cp_home.mkdir()
    approval = ApprovalService(secret=b"a" * 32, db_path=audit_db)
    plugin = _load(monkeypatch)
    plugin.set_control_plane(
        ControlPlane(
            ops=OfficialHermesOps(hermes_bin="hermes", hermes_home=str(cp_home), runner=runner),
            audit_db=audit_db,
            approval_service=approval,
        )
    )
    context = Context()
    plugin.register(context)
    preview = json.loads(
        context.entries["preview_profile"]["handler"](
            {"profile_id": "shopping", "action": "create"},
            **_dispatch(),
        )
    )
    assert preview["status"] == "preview"
    result = json.loads(
        context.entries["apply_profile"]["handler"](
            {"plan_id": preview["plan_id"]},
            **_dispatch(),
        )
    )
    assert result["status"] == "denied"
    assert "approval_id" in result["error"]
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    approved = json.loads(
        context.entries["apply_profile"]["handler"](
            {"plan_id": preview["plan_id"], "approval_id": token},
            **_dispatch(),
        )
    )
    assert approved["status"] == "applied"
    assert approved["success"] is True
    assert approved["official"]["argv"] == ["hermes", "profile", "create", "shopping"]


def test_control_plane_denies_non_bot_admin_caller(monkeypatch) -> None:
    plugin = _load(monkeypatch)
    plugin.set_caller_resolver(lambda _kwargs: "general")
    context = Context()
    plugin.register(context)

    preview = json.loads(
        context.entries["preview_bot"]["handler"](
            {"bot_id": "shopping"},
            **_dispatch(),
        )
    )
    apply_result = json.loads(
        context.entries["apply_bot"]["handler"](
            {"plan_id": "plan_" + "0" * 32, "approval_id": "approval-1"},
            **_dispatch(),
        )
    )

    assert preview["status"] == "denied"
    assert preview["success"] is False
    assert "bot_admin" in preview["error"]
    assert apply_result["status"] == "denied"
    assert apply_result["success"] is False


def test_control_plane_denies_missing_dispatch_context(monkeypatch) -> None:
    plugin = _load(monkeypatch)
    context = Context()
    plugin.register(context)

    result = json.loads(context.entries["preview_bot"]["handler"]({"bot_id": "shopping"}))

    assert result["status"] == "denied"
    assert result["success"] is False
    assert "session_id" in result["error"] or "caller" in result["error"]


def test_control_plane_apply_persists_audit_through_plugin(monkeypatch, tmp_path: Path) -> None:
    import subprocess

    from runtime.approval_token import ApprovalService
    from runtime.control_plane import ControlPlane
    from runtime.official_ops import OfficialHermesOps

    audit_db = tmp_path / "audit.db"
    cp_home = tmp_path / "cp-home"
    cp_home.mkdir()
    monkeypatch.setenv("CONTROL_PLANE_AUDIT_DB", str(audit_db))

    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout="created\n", stderr="")

    approval = ApprovalService(secret=b"a" * 32, db_path=audit_db)
    plugin = _load(monkeypatch)
    plugin.set_control_plane(
        ControlPlane(
            ops=OfficialHermesOps(hermes_bin="hermes", hermes_home=str(cp_home), runner=runner),
            audit_db=audit_db,
            approval_service=approval,
        )
    )
    context = Context()
    plugin.register(context)

    preview = json.loads(
        context.entries["preview_bot"]["handler"](
            {"bot_id": "shopping", "display_name": "Shopping bot"},
            **_dispatch(),
        )
    )
    assert preview["status"] == "preview"

    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    applied = json.loads(
        context.entries["apply_bot"]["handler"](
            {"plan_id": preview["plan_id"], "approval_id": token},
            **_dispatch(),
        )
    )
    assert applied["status"] == "applied"
    assert applied["verification"]["verified"] is False
    assert applied["verification"]["reason"] == "profile_list_unparseable"

    with __import__("sqlite3").connect(audit_db) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute("SELECT * FROM control_plane_audit").fetchall()
    assert len(rows) == 1
    assert rows[0]["operation"] == "bot"
    assert rows[0]["status"] == "applied"
    assert rows[0]["verified"] == 0
