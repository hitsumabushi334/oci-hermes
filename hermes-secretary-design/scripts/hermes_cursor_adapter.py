"""Executable entrypoint for the Hermes Cursor Adapter."""

from __future__ import annotations

import runpy
from pathlib import Path


if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).parents[1] / "cursor" / "adapter.py"), run_name="__main__")
