"""Run the checked-in Cursor direct Node runtime tests on every pytest pass."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
RUNTIME = ROOT / "cursor" / "provider-plugin" / "cursor" / "runtime"


@pytest.mark.node
def test_bundled_cursor_direct_runtime() -> None:
    test_files = sorted((RUNTIME / "test").glob("*.test.mjs"))
    assert test_files
    result = subprocess.run(
        ["node", "--test", *(str(path) for path in test_files)],
        cwd=RUNTIME,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
        shell=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
