"""Hermes model-provider plugin for the loopback Cursor adapter."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from providers import register_provider
from providers.base import ProviderProfile


_RUNTIME_TRUE = {"1", "true", "yes", "on"}


def _cursor_cli_autostart_requested(environ: dict[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    raw = env.get("HERMES_CURSOR_CLI_AUTOSTART", "")
    return raw.strip().lower() in _RUNTIME_TRUE


def _runtime_supervisor_path(environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    override = env.get("HERMES_CURSOR_RUNTIME_SUPERVISOR_SCRIPT", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[3] / "hooks" / "cursor-proxy-supervisor" / "runtime_supervisor.py"


def _adapter_is_healthy(environ: dict[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    host = env.get("HERMES_CURSOR_ADAPTER_HOST", "127.0.0.1")
    port = env.get("HERMES_CURSOR_ADAPTER_PORT", "8764")
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=0.4) as response:
            if getattr(response, "status", response.getcode()) != 200:
                return False
            payload = json.loads(response.read().decode("utf-8"))
            return payload.get("status") == "ok" and payload.get("upstream") == "ok"
    except (OSError, ValueError, json.JSONDecodeError, urllib.error.URLError):
        return False


def _start_cursor_runtime_for_cli(environ: dict[str, str] | None = None) -> bool:
    """Start the detached supervisor before CLI model discovery when enabled."""
    env = dict(os.environ if environ is None else environ)
    if not _cursor_cli_autostart_requested(env) or _adapter_is_healthy(env):
        return False
    script = _runtime_supervisor_path(env)
    if not script.is_file():
        return False
    child_env = dict(env)
    child_env["HERMES_CURSOR_RUNTIME_SUPERVISOR_STARTED"] = "1"
    kwargs = {
        "args": [sys.executable, str(script)],
        "env": child_env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "shell": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(**kwargs)
    except OSError:
        return False
    deadline = time.monotonic() + 30.0
    healthy = False
    while time.monotonic() < deadline:
        if _adapter_is_healthy(env):
            healthy = True
            break
        time.sleep(0.1)
    return healthy


register_provider(
    ProviderProfile(
        name="cursor",
        aliases=("cursor-proxy", "cursor-adapter"),
        api_mode="chat_completions",
        display_name="Cursor via Hermes Adapter",
        description="Cursor models through the fail-closed Hermes tool-call adapter",
        env_vars=("HERMES_CURSOR_ADAPTER_KEY", "HERMES_CURSOR_ADAPTER_BASE_URL"),
        base_url="http://127.0.0.1:8764/v1",
        auth_type="api_key",
        supports_vision=False,
        fallback_models=("cursor-auto@1", "cursor-confidential@1"),
        default_aux_model="cursor-auto@1",
    )
)


# Provider discovery is the earliest common path for `hermes model` and direct
# CLI calls.  The operation is opt-in and only passes environment variables to
# the detached supervisor; Cursor credentials remain owned by that child.
_start_cursor_runtime_for_cli()
