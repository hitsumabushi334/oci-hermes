"""Gateway startup hook that bootstraps the pinned cursor-api-proxy."""

from __future__ import annotations

import atexit
import hashlib
import io
import ipaddress
import logging
import os
import shutil
import subprocess
import tarfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

logger = logging.getLogger("hooks.cursor-proxy-supervisor")

HOOK_DIR = Path(__file__).resolve().parent
ARCHIVE_NAME = "cursor-api-proxy-runtime-1.2.0.tgz"
ARCHIVE_PATH = HOOK_DIR / "proxy" / ARCHIVE_NAME
DIGEST_PATH = HOOK_DIR / "proxy" / "archive.sha512"
CLI_RELATIVE_PATH = Path("package/dist/cli.js")
REQUIRED_RUNTIME_ENTRIES = (
    CLI_RELATIVE_PATH,
    Path("package/node_modules/chrome-launcher/package.json"),
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
HEALTH_PATH = "/v1/models"
HEALTH_TIMEOUT_SECONDS = 0.75
TERMINATE_TIMEOUT_SECONDS = 5.0

ALLOWED_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "CURSOR_API_KEY_FILE",
        "CURSOR_BRIDGE_HOST",
        "CURSOR_BRIDGE_PORT",
        "CURSOR_BRIDGE_CHAT_ONLY_WORKSPACE",
        "CURSOR_BRIDGE_MODE",
        "CURSOR_BRIDGE_FORCE",
        "CURSOR_BRIDGE_APPROVE_MCPS",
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
    "CURSOR_BRIDGE_LOG_CONTENT": "false",
    "CURSOR_BRIDGE_SANITIZE_POLICY": "telemetry-only",
}

FORBIDDEN_ENV_KEYS = frozenset({"HERMES_CURSOR_ADAPTER_KEY"})

_owned_child: subprocess.Popen[str] | None = None
_atexit_registered = False


class UnsafeArchiveError(ValueError):
    """Raised when a tar member fails safety checks."""


class ArchiveDigestError(ValueError):
    """Raised when archive bytes do not match the pinned digest."""


@dataclass(frozen=True)
class ProxyStartupResult:
    reused_existing: bool
    spawned: bool
    extract_dir: Path | None = None
    child_pid: int | None = None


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


def build_proxy_env(source: dict[str, str]) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in ALLOWED_ENV_KEYS:
        if key in source and key not in FORBIDDEN_ENV_KEYS:
            env[key] = source[key]
    env.update(LOCKED_POLICY_VALUES)
    if "CURSOR_BRIDGE_PORT" not in env:
        env["CURSOR_BRIDGE_PORT"] = str(DEFAULT_PORT)
    return env


def proxy_launch_argv(extract_dir: Path) -> list[str]:
    _ = extract_dir
    return ["node", str(CLI_RELATIVE_PATH).replace("\\", "/")]


def probe_loopback_health(
    host: str,
    port: int,
    *,
    path: str = HEALTH_PATH,
    opener=urllib.request.urlopen,
) -> bool:
    url = f"http://{host}:{port}{path}"
    try:
        with opener(url, timeout=HEALTH_TIMEOUT_SECONDS) as response:
            return 200 <= getattr(response, "status", response.getcode()) < 500
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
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
    if not _atexit_registered:
        atexit.register(terminate_owned_child)
        _atexit_registered = True


def terminate_owned_child() -> None:
    global _owned_child
    process = _owned_child
    _owned_child = None
    if process is None:
        return
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=TERMINATE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=TERMINATE_TIMEOUT_SECONDS)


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
        terminate_owned_child()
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


async def handle(event_type: str, context: dict) -> None:
    if event_type != "gateway:startup":
        return
    try:
        result = bootstrap_proxy_from_contract()
    except FileNotFoundError as exc:
        logger.error("cursor proxy bootstrap failed: %s", exc)
        raise
    except ArchiveDigestError as exc:
        logger.error("cursor proxy archive rejected: %s", exc)
        raise
    except UnsafeArchiveError as exc:
        logger.error("cursor proxy archive unsafe: %s", exc)
        raise

    if result.reused_existing:
        logger.info("reusing healthy cursor-api-proxy on loopback")
    else:
        logger.info(
            "started cursor-api-proxy pid=%s extract_dir=%s",
            result.child_pid,
            result.extract_dir,
        )
