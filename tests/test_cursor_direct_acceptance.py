from __future__ import annotations

import importlib.util
import inspect
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
ACCEPTANCE_PATH = ROOT / "scripts" / "cursor_direct_acceptance.py"
INSTALLER_PATH = ROOT / "scripts" / "install_cursor_direct.ps1"
PLUGIN_SOURCE = ROOT / "cursor" / "provider-plugin" / "cursor"


def _load_acceptance_module():
    spec = importlib.util.spec_from_file_location(
        "_cursor_direct_acceptance_test",
        ACCEPTANCE_PATH,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_grok_probe_has_no_empty_response_escape_hatch(monkeypatch) -> None:
    module = _load_acceptance_module()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            event = {"error": {"code": "CURSOR_EMPTY_RESPONSE"}}
            return iter([f"data: {json.dumps(event)}\n".encode()])

    monkeypatch.setattr(module, "urlopen", lambda *_args, **_kwargs: Response())

    assert "allow_empty_error" not in inspect.signature(
        module._stream_probe
    ).parameters
    with pytest.raises(module.AcceptanceFailure, match="CURSOR_EMPTY_RESPONSE"):
        module._stream_probe(
            token="local-key",
            model=module.GROK_LOW_ALIAS,
            prompt="non-empty",
            timeout=1,
        )


@pytest.mark.windows
def test_installer_rolls_back_plugin_legacy_artifacts_and_env(tmp_path: Path) -> None:
    hermes_home = tmp_path / "hermes"
    plugin_target = hermes_home / "plugins" / "model-providers" / "cursor"
    legacy_hook = hermes_home / "hooks" / "cursor-proxy-supervisor"
    plugin_target.mkdir(parents=True)
    legacy_hook.mkdir(parents=True)
    (plugin_target / "old-plugin.txt").write_text("old", encoding="utf-8")
    (legacy_hook / "old-hook.txt").write_text("old", encoding="utf-8")

    local_key_file = hermes_home / "local.key"
    cursor_key_file = hermes_home / "cursor-api.key"
    legacy_script = hermes_home / "legacy_adapter.py"
    local_key_file.write_text("local-secret\n", encoding="utf-8")
    cursor_key_file.write_text("opaque-api-key\n", encoding="utf-8")
    legacy_script.write_text(
        "import socket,sys,time\n"
        "s=socket.socket()\n"
        "s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)\n"
        "s.bind(('127.0.0.1',int(sys.argv[1])))\n"
        "s.listen()\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        direct_port = probe.getsockname()[1]
    env_before = (
        f"HERMES_CURSOR_ADAPTER_KEY_FILE={local_key_file}\n"
        f"HERMES_CURSOR_ADAPTER_SCRIPT={legacy_script}\n"
        f"CURSOR_API_KEY_FILE={cursor_key_file}\n"
        f"HERMES_CURSOR_DIRECT_PORT={direct_port}\n"
        "UNRELATED_SETTING=preserve-me\n"
    )
    (hermes_home / ".env").write_text(env_before, encoding="utf-8")
    (hermes_home / "config.yaml").write_text(
        "model_providers:\n"
        "  cursor:\n"
        "    api_key: local-secret\n",
        encoding="utf-8",
    )

    legacy_process = subprocess.Popen(
        [sys.executable, str(legacy_script), str(direct_port)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        shell=False,
    )
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", direct_port), timeout=0.1):
                break
        except OSError:
            time.sleep(0.05)
    else:
        legacy_process.kill()
        raise AssertionError("legacy adapter fixture did not listen")

    try:
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(INSTALLER_PATH),
                "-HermesHome",
                str(hermes_home),
                "-SourcePlugin",
                str(PLUGIN_SOURCE),
                "-TestFailurePoint",
                "after-plugin-swap",
            ],
            cwd=ROOT,
            text=True,
            encoding="utf-8", errors="replace",
            capture_output=True,
            check=False,
            shell=False,
            timeout=30,
        )
    finally:
        stopped_by_installer = legacy_process.poll() is not None
        if not stopped_by_installer:
            legacy_process.kill()
        legacy_process.wait(timeout=5)

    assert result.returncode != 0
    assert stopped_by_installer is True
    assert "CURSOR_DIRECT_TEST_FAILURE_AFTER_PLUGIN_SWAP" in (
        (result.stdout or "") + (result.stderr or "")
    )
    assert (plugin_target / "old-plugin.txt").read_text(encoding="utf-8") == "old"
    assert not (plugin_target / "plugin.yaml").exists()
    assert (legacy_hook / "old-hook.txt").read_text(encoding="utf-8") == "old"
    assert (hermes_home / ".env").read_text(encoding="utf-8") == env_before


@pytest.mark.windows
def test_installer_never_stops_a_near_match_legacy_process(tmp_path: Path) -> None:
    hermes_home = tmp_path / "hermes"
    hermes_home.mkdir()
    local_key_file = hermes_home / "local.key"
    cursor_key_file = hermes_home / "cursor-api.key"
    configured_script = hermes_home / "legacy_adapter.py"
    near_match_script = hermes_home / "legacy_adapter.py.near.py"
    local_key_file.write_text("local-secret\n", encoding="utf-8")
    cursor_key_file.write_text("opaque-api-key\n", encoding="utf-8")
    configured_script.write_text("# configured legacy path\n", encoding="utf-8")
    near_match_script.write_text(
        "import socket,sys,time\n"
        "s=socket.socket()\n"
        "s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)\n"
        "s.bind(('127.0.0.1',int(sys.argv[1])))\n"
        "s.listen()\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        direct_port = probe.getsockname()[1]
    (hermes_home / ".env").write_text(
        f"HERMES_CURSOR_ADAPTER_KEY_FILE={local_key_file}\n"
        f"HERMES_CURSOR_ADAPTER_SCRIPT={configured_script}\n"
        f"CURSOR_API_KEY_FILE={cursor_key_file}\n"
        f"HERMES_CURSOR_DIRECT_PORT={direct_port}\n",
        encoding="utf-8",
    )
    (hermes_home / "config.yaml").write_text(
        "model_providers:\n"
        "  cursor:\n"
        "    api_key: local-secret\n",
        encoding="utf-8",
    )
    near_process = subprocess.Popen(
        [sys.executable, str(near_match_script), str(direct_port)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        shell=False,
    )
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", direct_port), timeout=0.1):
                break
        except OSError:
            time.sleep(0.05)
    else:
        near_process.kill()
        raise AssertionError("near-match fixture did not listen")

    try:
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(INSTALLER_PATH),
                "-HermesHome",
                str(hermes_home),
                "-SourcePlugin",
                str(PLUGIN_SOURCE),
            ],
            cwd=ROOT,
            text=True,
            encoding="utf-8", errors="replace",
            capture_output=True,
            check=False,
            shell=False,
            timeout=30,
        )
        was_left_running = near_process.poll() is None
    finally:
        if near_process.poll() is None:
            near_process.kill()
        near_process.wait(timeout=5)

    assert result.returncode != 0
    assert "Refusing to stop a foreign listener" in (
        (result.stdout or "") + (result.stderr or "")
    )
    assert was_left_running is True
