from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).parents[1]
ALLOWED_KINDS = {"hermes_builtin", "hermes_plugin", "hermes_connector"}
FORBIDDEN_SIDECARS = {
    "readonly-browser",
    "attachment-relay",
    "delivery-relay",
    "gmail-specialist",
    "artifact-workspace",
    "obsidian-git-wrapper",
    "ops-observer",
    "shared-reference-service",
}


def _load_catalog() -> dict[str, Any]:
    document = yaml.safe_load(
        (ROOT / "config" / "toolsets.yml").read_text(encoding="utf-8")
    )
    assert isinstance(document, dict)
    catalog = document.get("toolset_catalog")
    assert isinstance(catalog, dict)
    return catalog


def test_catalog_uses_hermes_native_or_named_implementations() -> None:
    catalog = _load_catalog()

    for toolset_id, entry in catalog.items():
        assert isinstance(entry, dict), toolset_id
        kind = entry.get("kind")
        assert kind in ALLOWED_KINDS, f"{toolset_id} uses unsupported kind {kind!r}"
        if kind == "hermes_plugin":
            plugin = entry.get("plugin")
            assert isinstance(plugin, str) and plugin.strip(), (
                f"{toolset_id} hermes_plugin must name a plugin"
            )
        if kind == "hermes_connector":
            connector = entry.get("connector")
            assert isinstance(connector, str) and connector.strip(), (
                f"{toolset_id} hermes_connector must name a connector"
            )
            names = entry.get("tool_names")
            assert isinstance(names, list) and names, (
                f"{toolset_id} hermes_connector must list composed tool names"
            )
            assert all(str(name).startswith("connectors__") for name in names), (
                f"{toolset_id} tool_names must be connectors__ composed names"
            )


def test_catalog_does_not_use_removed_sidecar_implementations() -> None:
    catalog = _load_catalog()

    for toolset_id, entry in catalog.items():
        sidecar = entry.get("sidecar")
        assert sidecar not in FORBIDDEN_SIDECARS, (
            f"{toolset_id} points at removed sidecar {sidecar!r}"
        )
