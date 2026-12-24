"""Shared repository paths and standalone plugin loading for tests."""

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def prepend_path(path: Path) -> None:
    sys.path.insert(0, str(path))


def prepend_tool_path(name: str) -> None:
    prepend_path(REPO_ROOT / "tools" / name)


def load_plugin(name: str):
    plugin_dir = REPO_ROOT / "plugins" / name
    spec = importlib.util.spec_from_file_location(
        f"hermes_plugin_{name}", plugin_dir / "__init__.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
