from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from runtime.control_plane import ControlPlane, ControlPlaneError

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "templates"
TOOLSETS = ROOT / "config" / "toolsets.yml"
TEMPLATE_IDS = {
    "generic-specialist",
    "readonly-researcher",
    "external-service",
    "personal-data",
    "scheduler",
    "coding-worker",
    "domain-resource",
}
FORBIDDEN_SIDECARS = {
    "readonly-browser",
    "attachment-relay",
    "delivery-relay",
    "gmail-specialist",
    "artifact-workspace",
}


def _load_toolset_catalog() -> dict[str, dict[str, Any]]:
    document = yaml.safe_load(TOOLSETS.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    catalog = document.get("toolset_catalog")
    assert isinstance(catalog, dict)
    return catalog


def test_factory_templates_have_expected_ids_and_kinds() -> None:
    for template_id in TEMPLATE_IDS:
        template_path = TEMPLATES / template_id / "template.yml"
        assert template_path.is_file(), f"missing factory template: {template_id}"
        document = yaml.safe_load(template_path.read_text(encoding="utf-8"))
        assert isinstance(document, dict), template_id
        assert document.get("id") == template_id
        assert isinstance(document.get("kind"), str)


def test_control_plane_preview_succeeds_and_apply_requires_approval(tmp_path: Path) -> None:
    from runtime.official_ops import OfficialHermesOps

    cp_home = tmp_path / "cp-home"
    cp_home.mkdir()
    control_plane = ControlPlane(
        ops=OfficialHermesOps(hermes_home=str(cp_home)), audit_db=tmp_path / "audit.db"
    )
    candidate = {"id": "research_bot", "template": "generic-specialist"}

    preview = control_plane.preview("bot", candidate)

    assert preview["success"] is True
    assert preview["status"] == "preview"
    assert preview["operation"] == "bot"
    assert preview["approval_required"] is True
    with pytest.raises(ControlPlaneError, match="approval_id is required"):
        control_plane.apply("bot", preview["plan_id"])


def test_capability_catalog_uses_hermes_entries_not_forbidden_sidecars() -> None:
    catalog = _load_toolset_catalog()
    assert catalog
    assert all(isinstance(entry, dict) for entry in catalog.values())
    native_capabilities = {
        "web",
        "secretary_research_browser",
        "secretary_attachment_read",
        "secretary_artifact_workspace",
        "secretary_general_artifacts",
        "secretary_delivery",
    }
    assert native_capabilities <= catalog.keys()
    assert all(
        entry.get("kind") in {"hermes_builtin", "hermes_plugin", "hermes_connector"}
        for entry in catalog.values()
    )
    assert not any(
        entry.get("sidecar") in FORBIDDEN_SIDECARS for entry in catalog.values()
    )
