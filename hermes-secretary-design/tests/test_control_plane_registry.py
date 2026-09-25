"""Bot Admin control plane: registry and Discord channel operations queue requests."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1]))

from registry_fixtures import TRAVEL, copy_design_root  # noqa: E402
from runtime.approval_token import ApprovalService  # noqa: E402
from runtime.control_plane import ControlPlane, ControlPlaneError  # noqa: E402


def _plane(tmp_path: Path, root: Path) -> tuple[ControlPlane, ApprovalService, Path]:
    audit_db = tmp_path / "audit.db"
    approval = ApprovalService(secret=b"a" * 32, db_path=audit_db)
    spool = tmp_path / "spool"
    plane = ControlPlane(
        ops=None,
        audit_db=audit_db,
        approval_service=approval,
        registry_root=root,
        registry_spool=spool,
    )
    return plane, approval, spool


def test_preview_registry_shows_diff_and_apply_only_queues(tmp_path: Path) -> None:
    root = copy_design_root(tmp_path)
    before = (root / "config/profiles.yml").read_text(encoding="utf-8")
    plane, approval, spool = _plane(tmp_path, root)

    preview = plane.preview("registry", TRAVEL)

    assert preview["approval_required"] is True
    assert "travel" in preview["summary"]
    assert "+  travel:" in preview["diff"]
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result = plane.apply("registry", preview["plan_id"], approval_id=token)

    assert result["status"] == "queued"
    [request] = list(spool.glob("*.json"))
    assert json.loads(request.read_text(encoding="utf-8"))["approval"]["approver"] == "ops-lead"
    assert (root / "config/profiles.yml").read_text(encoding="utf-8") == before


def test_preview_discord_channel_create(tmp_path: Path) -> None:
    root = copy_design_root(tmp_path)
    plane, _, _ = _plane(tmp_path, root)

    preview = plane.preview("discord_channel", {"action": "create", "name": "calendar2", "profile_id": "calendar"})

    assert preview["discord_actions"] == [{"op": "create", "name": "calendar2", "route": "calendar2-channel"}]


def test_invalid_registry_candidate_fails_at_preview(tmp_path: Path) -> None:
    root = copy_design_root(tmp_path)
    plane, _, spool = _plane(tmp_path, root)

    with pytest.raises(ControlPlaneError):
        plane.preview("registry", {"action": "unregister", "profile_id": "bot_admin"})
    assert not spool.exists() or list(spool.iterdir()) == []


def test_registry_apply_requires_approval(tmp_path: Path) -> None:
    root = copy_design_root(tmp_path)
    plane, _, spool = _plane(tmp_path, root)
    preview = plane.preview("registry", TRAVEL)

    with pytest.raises(ControlPlaneError):
        plane.apply("registry", preview["plan_id"], approval_id="approval-1")
    assert not spool.exists() or list(spool.iterdir()) == []


def test_plugin_exposes_registry_and_discord_channel_tools(monkeypatch) -> None:
    import importlib.util
    import types

    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **extra: json.dumps(data if data is not None else extra)
    registry.tool_error = lambda message, **extra: json.dumps({"error": str(message), **extra})
    tools = types.ModuleType("tools")
    tools.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)
    root = Path(__file__).parents[1]
    spec = importlib.util.spec_from_file_location("cp_registry_plugin", root / "plugins" / "secretary_control_plane" / "__init__.py")
    plugin = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(plugin)

    class _Context:
        def __init__(self) -> None:
            self.entries: dict = {}

        def register_tool(self, **kwargs) -> None:
            self.entries[kwargs["name"]] = kwargs

    context = _Context()
    plugin.register(context)

    assert {"preview_registry", "apply_registry", "preview_discord_channel", "apply_discord_channel"} <= set(context.entries)
    for name in ("preview_registry", "preview_discord_channel"):
        assert "command" not in context.entries[name]["schema"].get("properties", {})
