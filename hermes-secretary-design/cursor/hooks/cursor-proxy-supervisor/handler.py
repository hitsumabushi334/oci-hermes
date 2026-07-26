"""Gateway startup hook that bootstraps the pinned cursor-api-proxy."""

from __future__ import annotations

import atexit
import hashlib
import importlib.util
import io
import ipaddress
import json
import logging
import os
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

logger = logging.getLogger("hooks.cursor-proxy-supervisor")

HOOK_DIR = Path(__file__).resolve().parent
CURSOR_DIR = HOOK_DIR.parents[1]
ARCHIVE_NAME = "cursor-api-proxy-runtime-1.2.0.tgz"
ARCHIVE_PATH = HOOK_DIR / "proxy" / ARCHIVE_NAME
DIGEST_PATH = HOOK_DIR / "proxy" / "archive.sha512"
CLI_RELATIVE_PATH = Path("package/dist/cli.js")
REQUIRED_RUNTIME_ENTRIES = (
    CLI_RELATIVE_PATH,
    Path("package/node_modules/chrome-launcher/package.json"),
    Path("package/dist/lib/workspace.js"),
    Path("package/dist/lib/acp-client.js"),
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
HEALTH_PATH = "/v1/models"
HEALTH_TIMEOUT_SECONDS = 0.75
TERMINATE_TIMEOUT_SECONDS = 5.0
ADAPTER_DEFAULT_HOST = "127.0.0.1"
ADAPTER_DEFAULT_PORT = 8764
ADAPTER_HEALTH_PATH = "/health"
ADAPTER_DEFAULT_PROXY_BASE_URL = "http://127.0.0.1:8765/v1"
ADAPTER_SCRIPT_PATH = CURSOR_DIR.parent / "scripts" / "hermes_cursor_adapter.py"
ADAPTER_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "SYSTEMROOT",
        "SystemRoot",
        "WINDIR",
        "TEMP",
        "TMP",
        "ComSpec",
        "HERMES_HOME",
        "HERMES_CURSOR_ADAPTER_KEY_FILE",
        "HERMES_CURSOR_ADAPTER_SCRIPT",
        "HERMES_CURSOR_ADAPTER_HOST",
        "HERMES_CURSOR_ADAPTER_PORT",
        "HERMES_CURSOR_PROXY_BASE_URL",
        "HERMES_CURSOR_MAX_CONCURRENCY",
        "HERMES_CURSOR_MAX_TURN_SECONDS",
        "HERMES_CURSOR_IDEMPOTENCY_TTL_SECONDS",
        "HERMES_CURSOR_IDEMPOTENCY_MAX_ENTRIES",
        "HERMES_CURSOR_TOOL_PROTOCOL_VERSION",
        "HERMES_CURSOR_MAX_TOOL_CALLS_PER_TURN",
        "HERMES_CURSOR_LOG_CONTENT",
        "HERMES_CURSOR_PROVIDER_AVAILABILITY_FILE",
    }
)
ALLOWED_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "SystemRoot",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "ComSpec",
        "SystemDrive",
        "ProgramData",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "PATHEXT",
        "OS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "NUMBER_OF_PROCESSORS",
        "VIRTUAL_ENV",
        "CURSOR_API_KEY_FILE",
        "CURSOR_AGENT_BIN",
        "CURSOR_CLI_BIN",
        "CURSOR_CLI_PATH",
        "CURSOR_AGENT_NODE",
        "CURSOR_AGENT_SCRIPT",
        "CURSOR_BRIDGE_HOST",
        "CURSOR_BRIDGE_PORT",
        "CURSOR_BRIDGE_TIMEOUT_MS",
        "CURSOR_BRIDGE_CHAT_ONLY_WORKSPACE",
        "CURSOR_BRIDGE_MODE",
        "CURSOR_BRIDGE_FORCE",
        "CURSOR_BRIDGE_APPROVE_MCPS",
        "CURSOR_BRIDGE_USE_ACP",
        "CURSOR_BRIDGE_VERBOSE",
        "CURSOR_BRIDGE_LOG_CONTENT",
        "CURSOR_BRIDGE_SANITIZE_POLICY",
    }
)
LOCKED_POLICY_VALUES = {
    "CURSOR_BRIDGE_HOST": "127.0.0.1",
    "CURSOR_BRIDGE_MODE": "ask",
    "CURSOR_BRIDGE_CHAT_ONLY_WORKSPACE": "true",
    "CURSOR_BRIDGE_FORCE": "false",
    "CURSOR_BRIDGE_APPROVE_MCPS": "false",
    # ACP advertises no filesystem/terminal capabilities, so the model cannot
    # execute Cursor-native Read/Glob/Grep/Shell tools in the Hermes path.
    "CURSOR_BRIDGE_USE_ACP": "true",
    "CURSOR_BRIDGE_LOG_CONTENT": "false",
    "CURSOR_BRIDGE_SANITIZE_POLICY": "telemetry-only",
}

FORBIDDEN_ENV_KEYS = frozenset(
    {
        "HERMES_CURSOR_ADAPTER_KEY",
        "HERMES_CURSOR_ADAPTER_KEY_FILE",
        "CURSOR_API_KEY",
        "CURSOR_AUTH_TOKEN",
    }
)
# The Adapter must receive the path to its own credential file so it can
# authenticate Hermes requests. That path is forbidden in the Proxy child,
# but is part of the Adapter child contract.
ADAPTER_FORBIDDEN_ENV_KEYS = FORBIDDEN_ENV_KEYS - {"HERMES_CURSOR_ADAPTER_KEY_FILE"}

_owned_child: subprocess.Popen[str] | None = None
_owned_children: list[subprocess.Popen[str]] = []
_atexit_registered = False
_provider_availability = None
_timeout_contract = None


class UnsafeArchiveError(ValueError):
    """Raised when a tar member fails safety checks."""


class ArchiveDigestError(ValueError):
    """Raised when archive bytes do not match the pinned digest."""


class CursorApiKeyError(ValueError):
    """Raised when the Cursor API key file cannot be used."""


@dataclass(frozen=True)
class ProxyStartupResult:
    reused_existing: bool
    spawned: bool
    extract_dir: Path | None = None
    child_pid: int | None = None


def _load_provider_availability():
    global _provider_availability
    if _provider_availability is not None:
        return _provider_availability
    module_path = CURSOR_DIR / "provider_availability.py"
    module_name = "cursor_provider_availability"
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load provider availability from {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    _provider_availability = module
    return module


def _load_timeout_contract():
    global _timeout_contract
    if _timeout_contract is not None:
        return _timeout_contract
    module_path = CURSOR_DIR / "timeout_contract.py"
    module_name = "cursor_timeout_contract"
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load timeout contract from {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    _timeout_contract = module
    return module

def _safe_failure_reason(exc: BaseException) -> str:
    return str(exc)


def read_cursor_api_key_secret(source: dict[str, str]) -> str:
    key_file = source.get("CURSOR_API_KEY_FILE", "").strip()
    if not key_file:
        raise CursorApiKeyError("CURSOR_API_KEY_FILE is required")
    path = Path(key_file)
    try:
        secret = path.read_text(encoding="utf-8").rstrip("\n")
    except FileNotFoundError as exc:
        raise CursorApiKeyError(f"CURSOR_API_KEY_FILE not found: {key_file}") from exc
    except PermissionError as exc:
        raise CursorApiKeyError(f"CURSOR_API_KEY_FILE not readable: {key_file}") from exc
    except OSError as exc:
        raise CursorApiKeyError(f"CURSOR_API_KEY_FILE unreadable: {key_file}") from exc
    if not secret.strip():
        raise CursorApiKeyError("CURSOR_API_KEY_FILE is empty")
    return secret



def read_pinned_digest(path: Path = DIGEST_PATH) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        return stripped.split()[0]
    raise ValueError(f"no digest found in {path}")


def verify_archive_digest(archive_bytes: bytes, expected_digest: str) -> bool:
    actual = hashlib.sha512(archive_bytes).hexdigest()
    return actual == expected_digest.lower()


def is_safe_tar_member(member: tarfile.TarInfo) -> bool:
    if member.issym() or member.islnk() or member.isdev() or member.isfifo():
        return False
    if member.ischr() or member.isblk():
        return False

    name = member.name
    if not name or name.startswith("/") or name.startswith("\\"):
        return False
    if name.startswith("./"):
        return False

    parts = PurePosixPath(name).parts
    if ".." in parts:
        return False
    return True


def cache_directory_for_digest(digest: str, cache_root: Path) -> Path:
    return cache_root / digest


def _cache_is_complete(cache_dir: Path) -> bool:
    return (cache_dir / ".complete").is_file() and all(
        (cache_dir / entry).is_file() for entry in REQUIRED_RUNTIME_ENTRIES
    )


def extract_archive_atomically(
    archive_bytes: bytes,
    *,
    digest: str,
    cache_root: Path,
) -> Path:
    cache_dir = cache_directory_for_digest(digest, cache_root)
    if _cache_is_complete(cache_dir):
        return cache_dir

    cache_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = cache_dir.parent / f".staging-{os.getpid()}-{digest[:12]}"
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=False)

    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
            for member in archive.getmembers():
                if not is_safe_tar_member(member):
                    raise UnsafeArchiveError(f"unsafe tar member: {member.name}")
            archive.extractall(path=staging_dir, filter="data")

        missing_entries = [
            entry
            for entry in REQUIRED_RUNTIME_ENTRIES
            if not (staging_dir / entry).is_file()
        ]
        if missing_entries:
            raise UnsafeArchiveError(
                f"missing required entries: {', '.join(map(str, missing_entries))}"
            )

        (staging_dir / ".complete").write_text("ok\n", encoding="utf-8")
        if cache_dir.exists():
            shutil.rmtree(cache_dir)
        staging_dir.replace(cache_dir)
        return cache_dir
    except Exception:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        raise


WORKSPACE_MODULE_RELATIVE = Path("package/dist/lib/workspace.js")
ACP_MODULE_RELATIVE = Path("package/dist/lib/acp-client.js")
NATIVE_TOOL_POLICY_MARKER = "HERMES_NATIVE_TOOL_DENY_V2"
LEGACY_NATIVE_TOOL_POLICY_MARKER = "HERMES_NATIVE_TOOL_DENY_V1"
ACP_MODEL_POLICY_MARKER = "HERMES_ACP_MODEL_ID_MAP_V1"
NATIVE_TOOL_DENY_RULES = ("Read(**)", "Glob(**)", "Grep(**)", "Write(**)", "Shell(*)")


def enforce_acp_model_id_policy(extract_dir: Path) -> Path:
    """Patch ACP model resolution to preserve Cursor's wire model ID.

    OMP keeps the display name and Cursor request model ID as separate fields.
    The pinned text proxy receives the latter, while ACP exposes both a display
    name and a modelId. Matching only ``name`` silently selected ``default[]``
    and caused the wrong Cursor model to run.
    """
    acp_module = extract_dir / ACP_MODULE_RELATIVE
    try:
        source = acp_module.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise UnsafeArchiveError("runtime is missing ACP model policy module") from exc
    if len(source.encode("utf-8")) > 4 * 1024 * 1024:
        raise UnsafeArchiveError("runtime ACP model policy module is too large")
    if ACP_MODEL_POLICY_MARKER in source:
        return acp_module
    old = """export function resolveAcpModelConfigValue(displayName, availableModels) {
    if (!availableModels?.length)
        return displayName;
    const hit = availableModels.find((m) => m.name === displayName);
    if (!hit) {
        debugAcp("ACP model: no catalog match for display name %j; falling back to default[]", displayName);
        return "default[]";
    }
    return hit.modelId;
}
"""
    replacement = """/* HERMES_ACP_MODEL_ID_MAP_V1 */
export function resolveAcpModelConfigValue(displayName, availableModels) {
    if (!availableModels?.length)
        return displayName;
    const requested = String(displayName ?? "").trim();
    const normalize = (value) => String(value ?? "").toLowerCase().replace(/[^a-z0-9]+/g, "");
    const comparable = (value) => {
        const normalized = normalize(value);
        return normalized.startsWith("cursor") ? [normalized, normalized.slice(6)] : [normalized];
    };
    const candidatesFor = (model) => [model.modelId, model.displayModelId, model.name, model.id];
    const exact = availableModels.find((m) =>
        m.name === requested || m.modelId === requested || m.displayModelId === requested || m.id === requested);
    const requestKeys = new Set(comparable(requested));
    const normalized = exact ?? availableModels.find((model) => candidatesFor(model).some((candidate) => comparable(candidate).some((key) => requestKeys.has(key))));
    if (!normalized) {
        debugAcp("ACP model: no catalog match for requested model %j; preserving requested ID", requested);
        return requested || displayName;
    }
    return normalized.modelId ?? normalized.displayModelId ?? normalized.name ?? requested;
}
"""
    if old not in source:
        raise UnsafeArchiveError("runtime ACP model resolver shape is unsupported")
    updated = source.replace(old, replacement, 1)
    staging = acp_module.with_suffix(acp_module.suffix + ".hermes-tmp")
    staging.write_text(updated, encoding="utf-8")
    staging.replace(acp_module)
    return acp_module


def enforce_native_tool_deny_policy(extract_dir: Path) -> Path:
    """Patch the pinned runtime's chat-only config to deny native Cursor tools.

    The runtime does not expose a command-line no-tools switch. ACP is the primary
    route (its initialize capabilities disable filesystem and terminal access),
    while this policy is a defence-in-depth fallback for CLI launches.
    """
    workspace_module = extract_dir / WORKSPACE_MODULE_RELATIVE
    try:
        source = workspace_module.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise UnsafeArchiveError("runtime is missing workspace policy module") from exc
    if len(source.encode("utf-8")) > 4 * 1024 * 1024:
        raise UnsafeArchiveError("runtime workspace policy module is too large")
    if NATIVE_TOOL_POLICY_MARKER in source:
        return workspace_module
    denied = json.dumps({"allow": [], "deny": list(NATIVE_TOOL_DENY_RULES)}, separators=(",", ":"))
    replacement = f"/* {NATIVE_TOOL_POLICY_MARKER} */ permissions: {denied},"
    legacy = (
        f"/* {LEGACY_NATIVE_TOOL_POLICY_MARKER} */ permissions: "
        + json.dumps({"allow": [], "deny": ["Read(**)", "Write(**)", "Shell(*)"]}, separators=(",", ":"))
        + ","
    )
    if legacy in source:
        updated = source.replace(legacy, replacement, 1)
    else:
        old = "permissions: { allow: [], deny: [] },"
        if old not in source:
            raise UnsafeArchiveError("runtime workspace policy shape is unsupported")
        updated = source.replace(old, replacement, 1)
    staging = workspace_module.with_suffix(workspace_module.suffix + ".hermes-tmp")
    staging.write_text(updated, encoding="utf-8")
    staging.replace(workspace_module)
    return workspace_module


def build_proxy_env(source: dict[str, str]) -> dict[str, str]:
    pair = _load_timeout_contract().resolve_timeout_pair(source)
    secret = read_cursor_api_key_secret(source)
    env: dict[str, str] = {}
    for key in ALLOWED_ENV_KEYS:
        if key in source and key not in FORBIDDEN_ENV_KEYS:
            env[key] = source[key]
    env.update(LOCKED_POLICY_VALUES)
    if "CURSOR_BRIDGE_PORT" not in env:
        env["CURSOR_BRIDGE_PORT"] = str(DEFAULT_PORT)
    env["CURSOR_API_KEY"] = secret
    env["CURSOR_AUTH_TOKEN"] = secret
    env["CURSOR_BRIDGE_TIMEOUT_MS"] = str(pair.bridge_timeout_ms)
    return env


def build_adapter_env(source: dict[str, str]) -> dict[str, str]:
    """Build the Adapter child environment without forwarding Cursor credentials."""
    key_file = source.get("HERMES_CURSOR_ADAPTER_KEY_FILE", "").strip()
    if not key_file:
        raise CursorApiKeyError("HERMES_CURSOR_ADAPTER_KEY_FILE is required for adapter autostart")
    env = {key: source[key] for key in ADAPTER_ENV_KEYS if key in source}
    env["HERMES_CURSOR_ADAPTER_KEY_FILE"] = key_file
    env.setdefault("HERMES_CURSOR_ADAPTER_HOST", ADAPTER_DEFAULT_HOST)
    env.setdefault("HERMES_CURSOR_ADAPTER_PORT", str(ADAPTER_DEFAULT_PORT))
    env.setdefault("HERMES_CURSOR_PROXY_BASE_URL", ADAPTER_DEFAULT_PROXY_BASE_URL)
    for forbidden in ADAPTER_FORBIDDEN_ENV_KEYS | {"CURSOR_API_KEY_FILE"}:
        env.pop(forbidden, None)
    return env


def adapter_launch_argv(source_env: dict[str, str] | None = None) -> list[str]:
    env = os.environ if source_env is None else source_env
    override = env.get("HERMES_CURSOR_ADAPTER_SCRIPT", "").strip()
    script_path = Path(override) if override else ADAPTER_SCRIPT_PATH
    if not script_path.is_file():
        raise FileNotFoundError(f"Hermes Cursor Adapter entrypoint not found: {script_path}")
    return [sys.executable, str(script_path)]


def probe_adapter_health(
    host: str,
    port: int,
    *,
    opener=urllib.request.urlopen,
) -> bool:
    url = f"http://{host}:{port}{ADAPTER_HEALTH_PATH}"
    try:
        with opener(url, timeout=HEALTH_TIMEOUT_SECONDS) as response:
            status = getattr(response, "status", response.getcode())
            if status != 200:
                return False
            content_type = response.headers.get("Content-Type", "")
            if "application/json" not in content_type.lower():
                return False
            payload = json.loads(response.read().decode("utf-8"))
            return isinstance(payload, dict) and payload.get("status") == "ok" and payload.get("upstream") == "ok"
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return False


def launch_adapter_process(
    *,
    env: dict[str, str],
    source_env: dict[str, str] | None = None,
    popen_factory=subprocess.Popen,
) -> subprocess.Popen[str]:
    return popen_factory(
        args=adapter_launch_argv(source_env),
        cwd=CURSOR_DIR.parent,
        env=env,
        shell=False,
    )


@dataclass(frozen=True)
class AdapterStartupResult:
    reused_existing: bool
    spawned: bool
    child_pid: int | None = None


def ensure_adapter_running(
    *,
    source_env: dict[str, str],
    host: str = ADAPTER_DEFAULT_HOST,
    port: int = ADAPTER_DEFAULT_PORT,
    health_probe=probe_adapter_health,
    popen_factory=subprocess.Popen,
    readiness_timeout: float = 10.0,
    readiness_interval: float = 0.1,
) -> AdapterStartupResult:
    if not is_loopback_host(host):
        raise ValueError("adapter host must be loopback")
    if health_probe(host, port):
        return AdapterStartupResult(reused_existing=True, spawned=False)
    child = launch_adapter_process(
        env=build_adapter_env(source_env),
        source_env=source_env,
        popen_factory=popen_factory,
    )
    register_owned_child(child)
    if not wait_for_proxy_health(
        host,
        port,
        health_probe=health_probe,
        timeout=readiness_timeout,
        interval=readiness_interval,
    ):
        _terminate_process(child)
        if child in _owned_children:
            _owned_children.remove(child)
        raise RuntimeError("hermes-cursor-adapter did not become healthy")
    return AdapterStartupResult(reused_existing=False, spawned=True, child_pid=child.pid)


def proxy_launch_argv(extract_dir: Path) -> list[str]:
    _ = extract_dir
    return ["node", str(CLI_RELATIVE_PATH).replace("\\", "/")]


def _health_payload_is_valid(
    payload: object,
    *,
    expected_model_ids: frozenset[str] | None = None,
) -> bool:
    if not isinstance(payload, dict):
        return False
    if payload.get("object") != "list":
        return False
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        return False
    model_ids: set[str] = set()
    for entry in data:
        if not isinstance(entry, dict):
            return False
        model_id = entry.get("id")
        if not isinstance(model_id, str) or not model_id.strip():
            return False
        model_ids.add(model_id)
    if expected_model_ids is not None and not expected_model_ids.intersection(model_ids):
        return False
    return True


def probe_loopback_health(
    host: str,
    port: int,
    *,
    path: str = HEALTH_PATH,
    opener=urllib.request.urlopen,
    expected_model_ids: frozenset[str] | None = None,
) -> bool:
    url = f"http://{host}:{port}{path}"
    try:
        with opener(url, timeout=HEALTH_TIMEOUT_SECONDS) as response:
            status = getattr(response, "status", response.getcode())
            if status != 200:
                return False
            content_type = response.headers.get("Content-Type", "")
            if "application/json" not in content_type.lower():
                return False
            raw = response.read()
            if not raw or raw.lstrip().startswith(b"<"):
                return False
            payload = json.loads(raw.decode("utf-8"))
            return _health_payload_is_valid(
                payload,
                expected_model_ids=expected_model_ids,
            )
    except (
        urllib.error.URLError,
        urllib.error.HTTPError,
        TimeoutError,
        OSError,
        ValueError,
        json.JSONDecodeError,
        UnicodeDecodeError,
    ):
        return False


def launch_proxy_process(
    *,
    extract_dir: Path,
    env: dict[str, str],
    popen_factory=subprocess.Popen,
) -> subprocess.Popen[str]:
    return popen_factory(
        args=proxy_launch_argv(extract_dir),
        cwd=extract_dir,
        env=env,
        shell=False,
    )


def register_owned_child(process: subprocess.Popen[str]) -> None:
    global _owned_child, _atexit_registered
    _owned_child = process
    _owned_children.append(process)
    if not _atexit_registered:
        atexit.register(terminate_owned_child)
        _atexit_registered = True


def _terminate_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=TERMINATE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=TERMINATE_TIMEOUT_SECONDS)


def terminate_owned_child() -> None:
    global _owned_child
    processes = list(reversed(_owned_children))
    _owned_children.clear()
    _owned_child = None
    for process in processes:
        _terminate_process(process)


def _default_cache_root() -> Path:
    override = os.environ.get("HERMES_CURSOR_PROXY_CACHE")
    if override:
        return Path(override)
    return Path.home() / ".cache" / "hermes-secretary" / "cursor-api-proxy"


def is_loopback_host(host: str) -> bool:
    """Return whether a proxy host is loopback-only."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def wait_for_proxy_health(
    host: str,
    port: int,
    *,
    health_probe=probe_loopback_health,
    timeout: float = 10.0,
    interval: float = 0.1,
) -> bool:
    """Wait until the newly started proxy accepts health requests."""
    deadline = time.monotonic() + max(timeout, 0.0)
    while True:
        if health_probe(host, port):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(interval, max(deadline - time.monotonic(), 0.0)))


def ensure_proxy_running(
    *,
    archive_bytes: bytes,
    pinned_digest: str,
    cache_root: Path,
    host: str,
    port: int,
    source_env: dict[str, str],
    health_probe=probe_loopback_health,
    popen_factory=subprocess.Popen,
    readiness_timeout: float = 10.0,
    readiness_interval: float = 0.1,
) -> ProxyStartupResult:
    if not is_loopback_host(host):
        raise ValueError("proxy host must be loopback")

    if health_probe(host, port):
        return ProxyStartupResult(reused_existing=True, spawned=False)

    if not verify_archive_digest(archive_bytes, pinned_digest):
        raise ArchiveDigestError("archive digest mismatch")

    extract_dir = extract_archive_atomically(
        archive_bytes,
        digest=pinned_digest,
        cache_root=cache_root,
    )
    enforce_native_tool_deny_policy(extract_dir)
    enforce_acp_model_id_policy(extract_dir)
    child = launch_proxy_process(
        extract_dir=extract_dir,
        env=build_proxy_env(source_env),
        popen_factory=popen_factory,
    )
    register_owned_child(child)
    if not wait_for_proxy_health(
        host,
        port,
        health_probe=health_probe,
        timeout=readiness_timeout,
        interval=readiness_interval,
    ):
        _terminate_process(child)
        if child in _owned_children:
            _owned_children.remove(child)
        raise RuntimeError("cursor-api-proxy did not become healthy")

    return ProxyStartupResult(
        reused_existing=False,
        spawned=True,
        extract_dir=extract_dir,
        child_pid=child.pid,
    )


def bootstrap_proxy_from_contract(
    *,
    archive_path: Path = ARCHIVE_PATH,
    digest_path: Path = DIGEST_PATH,
    cache_root: Path | None = None,
    source_env: dict[str, str] | None = None,
    health_probe=probe_loopback_health,
    popen_factory=subprocess.Popen,
) -> ProxyStartupResult:
    pinned_digest = read_pinned_digest(digest_path)
    archive_bytes = archive_path.read_bytes()
    env_source = dict(os.environ if source_env is None else source_env)
    host = env_source.get("CURSOR_BRIDGE_HOST", DEFAULT_HOST)
    port = int(env_source.get("CURSOR_BRIDGE_PORT", str(DEFAULT_PORT)))
    return ensure_proxy_running(
        archive_bytes=archive_bytes,
        pinned_digest=pinned_digest,
        cache_root=cache_root or _default_cache_root(),
        host=host,
        port=port,
        source_env=env_source,
        health_probe=health_probe,
        popen_factory=popen_factory,
    )


def adapter_autostart_requested(source_env: dict[str, str]) -> bool:
    """Start the Adapter when its key contract is configured unless disabled."""
    raw = source_env.get("HERMES_CURSOR_ADAPTER_AUTOSTART")
    if raw is None:
        return bool(source_env.get("HERMES_CURSOR_ADAPTER_KEY_FILE", "").strip())
    return raw.strip().lower() in {"1", "true", "yes", "on"}


async def handle(event_type: str, context: dict) -> None:
    if event_type != "gateway:startup":
        return

    availability = _load_provider_availability()
    state_path = availability.resolve_state_path()
    source_env = dict(os.environ)
    try:
        result = bootstrap_proxy_from_contract(source_env=source_env)
        adapter_result = None
        if adapter_autostart_requested(source_env):
            adapter_result = ensure_adapter_running(
                source_env=source_env,
                host=source_env.get("HERMES_CURSOR_ADAPTER_HOST", ADAPTER_DEFAULT_HOST),
                port=int(source_env.get("HERMES_CURSOR_ADAPTER_PORT", str(ADAPTER_DEFAULT_PORT))),
            )
    except (
        ArchiveDigestError,
        CursorApiKeyError,
        FileNotFoundError,
        OSError,
        RuntimeError,
        UnsafeArchiveError,
        ValueError,
    ) as exc:
        reason = _safe_failure_reason(exc)
        availability.mark_cursor_unavailable(reason=reason, path=state_path)
        logger.error(
            "cursor runtime bootstrap failed; cursor aliases unavailable: %s",
            reason,
        )
        return

    availability.mark_cursor_available(path=state_path)
    if result.reused_existing:
        logger.info("reusing healthy cursor-api-proxy on loopback")
    else:
        logger.info(
            "started cursor-api-proxy pid=%s extract_dir=%s",
            result.child_pid,
            result.extract_dir,
        )
    if adapter_result is not None:
        if adapter_result.reused_existing:
            logger.info("reusing healthy hermes-cursor-adapter on loopback")
        else:
            logger.info("started hermes-cursor-adapter pid=%s", adapter_result.child_pid)
