"""Hermes model-provider plugin for the direct Cursor AgentService bridge."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from providers import register_provider
from providers.base import ProviderProfile

_RUNTIME_TRUE = {"1", "true", "yes", "on"}
_PROTOCOL_VERSION = 1
_START_TIMEOUT_SECONDS = 30.0
_DOTENV_RUNTIME_KEYS = (
    "HERMES_CURSOR_DIRECT_AUTOSTART",
    "HERMES_CURSOR_DIRECT_NODE",
    "HERMES_CURSOR_DIRECT_HOST",
    "HERMES_CURSOR_DIRECT_PORT",
    "HERMES_CURSOR_DIRECT_KEY_FILE",
    "CURSOR_API_KEY_FILE",
    "CURSOR_ACCESS_TOKEN_FILE",
    "CURSOR_REFRESH_TOKEN_FILE",
    "HERMES_CURSOR_DIRECT_DIAGNOSTICS_FILE",
)
_SECRET_ENV_KEYS = (
    "CURSOR_ACCESS_TOKEN",
    "CURSOR_REFRESH_TOKEN",
    "CURSOR_API_KEY",
    "CURSOR_API_KEY_FILE",
    "HERMES_CURSOR_DIRECT_KEY",
    "HERMES_CURSOR_ADAPTER_KEY",
)
_PLUGIN_ROOT = Path(__file__).resolve().parent
_DEFAULT_BUNDLE = _PLUGIN_ROOT / "runtime" / "dist" / "cursor-direct-bridge.mjs"


class CursorDirectProfile(ProviderProfile):
    """OpenAI-compatible profile backed by the loopback direct bridge."""

    def build_extra_body(
        self, *, session_id: str | None = None, **context: object
    ) -> dict[str, str]:
        del context
        return {"hermes_session_id": session_id} if session_id else {}


def _dotenv_value(name: str) -> str:
    """Read one Hermes-managed value without logging or exposing its value."""
    try:
        from hermes_cli.config import get_env_value_prefer_dotenv

        return str(get_env_value_prefer_dotenv(name) or "").strip()
    except Exception:  # noqa: BLE001 - provider discovery must survive config load failures
        return ""


def _hydrate_runtime_env(env: dict[str, str]) -> dict[str, str]:
    """Hydrate only direct-runtime flags and file paths from Hermes' ``.env``."""
    for name in _DOTENV_RUNTIME_KEYS:
        value = _dotenv_value(name)
        if value:
            # Preserve the user's established rule: the managed .env owns this
            # narrow runtime contract. Cursor token values are not allowlisted.
            env[name] = value
    return env


def _direct_runtime_autostart_requested(
    environ: dict[str, str] | None = None,
) -> bool:
    env = os.environ if environ is None else environ
    raw = str(env.get("HERMES_CURSOR_DIRECT_AUTOSTART", "") or "").strip()
    if not raw and environ is None:
        raw = _dotenv_value("HERMES_CURSOR_DIRECT_AUTOSTART")
    if raw:
        return raw.lower() in _RUNTIME_TRUE
    key_file = str(env.get("HERMES_CURSOR_DIRECT_KEY_FILE", "") or "").strip()
    if not key_file and environ is None:
        key_file = _dotenv_value("HERMES_CURSOR_DIRECT_KEY_FILE")
    return bool(key_file)


def _bundle_path(environ: dict[str, str]) -> Path:
    del environ
    return _DEFAULT_BUNDLE


def _bundle_build_id(environ: dict[str, str]) -> str:
    bundle = _bundle_path(environ)
    try:
        digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    except OSError as exc:
        raise RuntimeError("CURSOR_DIRECT_BUNDLE_UNREADABLE") from exc
    return f"sha256:{digest}"


def _direct_runtime_health_status(environ: dict[str, str] | None = None) -> str:
    env = dict(os.environ if environ is None else environ)
    host = str(env.get("HERMES_CURSOR_DIRECT_HOST", "127.0.0.1"))
    port = str(env.get("HERMES_CURSOR_DIRECT_PORT", "8764"))
    expected = {
        "service": "hermes-cursor-direct",
        "protocol_version": _PROTOCOL_VERSION,
        "build": _bundle_build_id(env),
        "status": "healthy",
    }
    local_key = str(env.get("HERMES_CURSOR_DIRECT_KEY", "") or "").strip()
    if not local_key:
        key_path = str(env.get("HERMES_CURSOR_DIRECT_KEY_FILE", "") or "").strip()
        try:
            local_key = Path(key_path).read_text(encoding="utf-8").strip()
        except OSError:
            return "down"
    if not local_key:
        return "down"
    request = urllib.request.Request(
        f"http://{host}:{port}/health",
        headers={"Authorization": f"Bearer {local_key}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(
            request,
            timeout=0.4,
        ) as response:
            status = getattr(response, "status", None)
            if status is None:
                status = response.getcode()
            if status != 200:
                return "foreign"
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError:
        return "foreign"
    except (OSError, ValueError, json.JSONDecodeError, urllib.error.URLError):
        return "down"
    return "healthy" if payload == expected else "foreign"


def _direct_runtime_is_healthy(
    environ: dict[str, str] | None = None,
) -> bool:
    return _direct_runtime_health_status(environ) == "healthy"


def _load_local_key_for_hermes(env: dict[str, str]) -> None:
    key_path = str(env.get("HERMES_CURSOR_DIRECT_KEY_FILE", "") or "").strip()
    if not key_path:
        return
    try:
        key = Path(key_path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RuntimeError("CURSOR_DIRECT_KEY_FILE_UNREADABLE") from exc
    if not key:
        raise RuntimeError("CURSOR_DIRECT_KEY_FILE_EMPTY")
    # Hermes needs the loopback bearer value. The child receives only its file
    # path, and this internal value is explicitly removed from the child env.
    env["HERMES_CURSOR_DIRECT_KEY"] = key


def _start_cursor_direct_runtime(
    environ: dict[str, str] | None = None,
) -> bool:
    if environ is None:
        _hydrate_runtime_env(os.environ)
        _load_local_key_for_hermes(os.environ)
    env = dict(os.environ if environ is None else environ)
    if not _direct_runtime_autostart_requested(env):
        return False

    initial_status = _direct_runtime_health_status(env)
    if initial_status == "healthy":
        return False
    if initial_status == "foreign":
        raise RuntimeError("CURSOR_DIRECT_FOREIGN_LISTENER")

    bundle = _bundle_path(env)
    key_file = Path(str(env.get("HERMES_CURSOR_DIRECT_KEY_FILE", "")))
    api_key_value = str(env.get("CURSOR_API_KEY_FILE", "") or "").strip()
    access_token_value = str(
        env.get("CURSOR_ACCESS_TOKEN_FILE", "") or ""
    ).strip()
    api_key_file = Path(api_key_value) if api_key_value else None
    access_token_file = Path(access_token_value) if access_token_value else None
    refresh_token_value = str(env.get("CURSOR_REFRESH_TOKEN_FILE", "") or "")
    refresh_token_file = Path(refresh_token_value) if refresh_token_value else None
    if not bundle.is_file():
        raise RuntimeError("CURSOR_DIRECT_BUNDLE_MISSING")
    if not key_file.is_file():
        raise RuntimeError("CURSOR_DIRECT_KEY_FILE_MISSING")
    if (api_key_file is None) == (access_token_file is None):
        raise RuntimeError("CURSOR_CREDENTIAL_FILE_CONFLICT")
    if api_key_file is not None and not api_key_file.is_file():
        raise RuntimeError("CURSOR_API_KEY_FILE_MISSING")
    if access_token_file is not None and not access_token_file.is_file():
        raise RuntimeError("CURSOR_ACCESS_TOKEN_FILE_MISSING")
    if refresh_token_file is not None and not refresh_token_file.is_file():
        raise RuntimeError("CURSOR_REFRESH_TOKEN_FILE_MISSING")

    node = str(env.get("HERMES_CURSOR_DIRECT_NODE", "node") or "node")
    host = str(env.get("HERMES_CURSOR_DIRECT_HOST", "127.0.0.1"))
    port = str(env.get("HERMES_CURSOR_DIRECT_PORT", "8764"))
    args = [
        node,
        str(bundle),
        "--host",
        host,
        "--port",
        port,
        "--local-key-file",
        str(key_file),
    ]
    if api_key_file is not None:
        args.extend(["--cursor-api-key-file", str(api_key_file)])
    else:
        args.extend([
            "--cursor-access-token-file",
            str(access_token_file),
        ])
    if refresh_token_file is not None:
        args.extend(["--cursor-refresh-token-file", str(refresh_token_file)])
    diagnostics = str(
        env.get("HERMES_CURSOR_DIRECT_DIAGNOSTICS_FILE", "") or ""
    ).strip()
    if diagnostics:
        args.extend(["--diagnostics-file", diagnostics])

    log_path = _PLUGIN_ROOT / "runtime" / "cursor-direct-runtime.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    child_env = dict(env)
    for name in _SECRET_ENV_KEYS:
        child_env.pop(name, None)

    kwargs: dict[str, object] = {
        "args": args,
        "env": child_env,
        "stdin": subprocess.DEVNULL,
        "shell": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    else:
        kwargs["start_new_session"] = True

    try:
        with log_path.open("a", encoding="utf-8", buffering=1) as log_file:
            kwargs["stdout"] = log_file
            kwargs["stderr"] = log_file
            subprocess.Popen(**kwargs)
    except OSError as exc:
        raise RuntimeError("CURSOR_DIRECT_START_FAILED") from exc

    deadline = time.monotonic() + _START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        status = _direct_runtime_health_status(env)
        if status == "healthy":
            return True
        if status == "foreign":
            raise RuntimeError("CURSOR_DIRECT_FOREIGN_LISTENER")
        time.sleep(0.1)
    raise RuntimeError("CURSOR_DIRECT_START_TIMEOUT")


_hydrate_runtime_env(os.environ)
_load_local_key_for_hermes(os.environ)
_direct_host = str(os.environ.get("HERMES_CURSOR_DIRECT_HOST", "127.0.0.1"))
_direct_port = str(os.environ.get("HERMES_CURSOR_DIRECT_PORT", "8764"))

register_provider(
    CursorDirectProfile(
        name="cursor",
        aliases=("cursor-direct", "cursor-proxy", "cursor-adapter"),
        api_mode="chat_completions",
        display_name="Cursor Direct",
        description="Cursor AgentService models through a Hermes-owned tool bridge",
        env_vars=("HERMES_CURSOR_DIRECT_KEY",),
        base_url=f"http://{_direct_host}:{_direct_port}/v1",
        auth_type="api_key",
        supports_vision=False,
        fallback_models=(),
        default_aux_model="",
    )
)


# Provider discovery is the earliest shared path for interactive and
# non-interactive Hermes CLI model loading.
_start_cursor_direct_runtime()
