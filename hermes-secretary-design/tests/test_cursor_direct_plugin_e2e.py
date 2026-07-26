"""Process-boundary checks for the executable Cursor direct bundle."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path


ROOT = Path(__file__).parents[1]
BUNDLE = (
    ROOT
    / "cursor"
    / "provider-plugin"
    / "cursor"
    / "runtime"
    / "dist"
    / "cursor-direct-bridge.mjs"
)


def test_bundle_rejects_non_loopback_before_network_access(tmp_path: Path) -> None:
    local_key = "local-process-secret"
    cursor_access = "cursor-process-secret"
    key_file = tmp_path / "local.key"
    credential_file = tmp_path / "cursor.json"
    key_file.write_text(local_key + "\n", encoding="utf-8")
    credential_file.write_text(
        json.dumps({"access": cursor_access}),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            "node",
            str(BUNDLE),
            "--host",
            "0.0.0.0",
            "--port",
            "0",
            "--local-key-file",
            str(key_file),
            "--cursor-credential-file",
            str(credential_file),
        ],
        cwd=BUNDLE.parent,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
        shell=False,
        timeout=10,
    )

    assert result.returncode == 1
    record = json.loads(result.stderr.strip())
    assert record == {
        "event": "fatal",
        "error_code": "CURSOR_BIND_NOT_LOOPBACK",
    }
    assert local_key not in result.stdout + result.stderr
    assert cursor_access not in result.stdout + result.stderr
