"""Shared helpers: a disposable copy of the design package for registry tests."""

from __future__ import annotations

import shutil
from pathlib import Path

DESIGN_ROOT = Path(__file__).parents[1]
_IGNORE = shutil.ignore_patterns(
    ".venv", "node_modules", ".git", "__pycache__", ".ruff_cache", ".codex-tmp", ".serena", "tests"
)


def copy_design_root(tmp_path: Path) -> Path:
    target = tmp_path / "design"
    shutil.copytree(DESIGN_ROOT, target, ignore=_IGNORE)
    return target


TRAVEL = {
    "action": "register",
    "profile_id": "travel",
    "display_name": "Travel Agent",
    "role": "specialist",
    "classification_ceiling": "CONFIDENTIAL",
    "allowed_capabilities": ["travel.plan"],
    "allowed_initiators": ["general", "worker"],
    "toolsets": ["clarify", "secretary_current_datetime"],
    "router_description": "旅行の手配・移動の計画",
}
