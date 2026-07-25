"""Security and lifecycle contract tests for the Cursor proxy gateway hook."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import subprocess
import sys
import tarfile
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import pytest
import yaml

ROOT = Path(__file__).parents[1]
RUNTIME_DIR = ROOT / "cursor" / "hooks" / "cursor-proxy-supervisor"
HOOK_YAML = RUNTIME_DIR / "HOOK.yaml"
HANDLER_PY = RUNTIME_DIR / "handler.py"
DIGEST_FILE = RUNTIME_DIR / "proxy" / "archive.sha512"
ARCHIVE_NAME = "cursor-api-proxy-runtime-1.2.0.tgz"
ARCHIVE_PATH = RUNTIME_DIR / "proxy" / ARCHIVE_NAME

FORBIDDEN_ENV = "HERMES_CURSOR_ADAPTER_KEY"
REQUIRED_POLICY = {
    "CURSOR_BRIDGE_HOST": "127.0.0.1",
    "CURSOR_BRIDGE_MODE": "ask",
    "CURSOR_BRIDGE_CHAT_ONLY_WORKSPACE": "true",
    "CURSOR_BRIDGE_FORCE": "false",
    "CURSOR_BRIDGE_APPROVE_MCPS": "false",
    "CURSOR_BRIDGE_LOG_CONTENT": "false",
}


def _load_runtime_module(name: str = "cursor_proxy_runtime_test") -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, HANDLER_PY)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _sha512_hex(data: bytes) -> str:
    return hashlib.sha512(data).hexdigest()


def _build_tar_bytes(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, payload in members.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def _build_minimal_proxy_archive() -> bytes:
    return _build_tar_bytes(
        {
            "package/dist/cli.js": b"ok",
            "package/node_modules/chrome-launcher/package.json": b"{}",
        }
    )


@pytest.fixture
def runtime_module() -> ModuleType:
    return _load_runtime_module(f"cursor_proxy_runtime_{id(object())}")


def test_hook_yaml_declares_gateway_startup() -> None:
    """Break caught: Hermes never runs the proxy bootstrap because the hook event drifts."""
    manifest = yaml.safe_load(HOOK_YAML.read_text(encoding="utf-8"))
    assert manifest["events"] == ["gateway:startup"]
    assert manifest["name"]


def test_handler_has_no_import_time_spawn_or_network(monkeypatch) -> None:
    """Break caught: importing the hook starts Node or performs network I/O."""
    spawn_calls: list[tuple] = []

    def _forbidden_popen(*args, **kwargs):
        spawn_calls.append((args, kwargs))
        raise AssertionError("subprocess.Popen must not run at import time")

    monkeypatch.setattr(subprocess, "Popen", _forbidden_popen)
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("network I/O must not run at import time")
        ),
    )
    _load_runtime_module(f"cursor_proxy_runtime_import_{id(object())}")
    assert spawn_calls == []


def test_archive_contract_paths_exist_as_metadata(runtime_module: ModuleType) -> None:
    """Break caught: operators cannot locate the pinned archive contract."""
    assert runtime_module.ARCHIVE_PATH == ARCHIVE_PATH
    assert ARCHIVE_PATH.is_file()
    assert DIGEST_FILE.is_file()
    pinned = runtime_module.read_pinned_digest(DIGEST_FILE)
    assert len(pinned) == 128
    assert runtime_module.verify_archive_digest(ARCHIVE_PATH.read_bytes(), pinned)

def test_runtime_archive_contains_cli_and_chrome_launcher() -> None:
    """Break caught: the offline bundle starts without its static dependency."""
    with tarfile.open(ARCHIVE_PATH, "r:gz") as archive:
        names = set(archive.getnames())

    assert "package/dist/cli.js" in names
    assert "package/node_modules/chrome-launcher/package.json" in names
    assert DIGEST_FILE.read_text(encoding="utf-8").split()[1] == ARCHIVE_NAME


@pytest.mark.parametrize(
    ("member_name", "expected_safe"),
    [
        ("package/dist/cli.js", True),
        ("./package/dist/cli.js", False),
        ("/etc/passwd", False),
        ("../escape.txt", False),
        ("package/../../etc/passwd", False),
        ("package/link", False),
    ],
)
def test_tar_member_safety(
    runtime_module: ModuleType, member_name: str, expected_safe: bool
) -> None:
    """Break caught: archive extraction enables traversal or absolute-path writes."""
    member = tarfile.TarInfo(name=member_name)
    if member_name.endswith("link"):
        member.type = tarfile.SYMTYPE
        member.linkname = "../../outside"
    assert runtime_module.is_safe_tar_member(member) is expected_safe


def test_verify_archive_digest_rejects_tampered_bytes(runtime_module: ModuleType) -> None:
    """Break caught: a modified archive is extracted without digest failure."""
    payload = _build_tar_bytes({"package/dist/cli.js": b"console.log('ok')\n"})
    good = _sha512_hex(payload)
    assert runtime_module.verify_archive_digest(payload, good) is True
    assert runtime_module.verify_archive_digest(payload, "0" * 128) is False


def test_cache_directory_is_deterministic_from_digest(runtime_module: ModuleType) -> None:
    """Break caught: repeated startups rebuild unrelated cache locations."""
    digest = "a" * 128
    first = runtime_module.cache_directory_for_digest(digest, Path("/tmp/cache"))
    second = runtime_module.cache_directory_for_digest(digest, Path("/tmp/cache"))
    assert first == second
    assert digest in str(first)


def test_extract_archive_is_atomic_and_rejects_unsafe_members(
    runtime_module: ModuleType, tmp_path: Path
) -> None:
    """Break caught: partial extraction or unsafe members land outside the cache."""
    safe = _build_minimal_proxy_archive()
    digest = _sha512_hex(safe)
    cache_root = tmp_path / "cache"
    target = runtime_module.extract_archive_atomically(
        safe, digest=digest, cache_root=cache_root
    )
    assert (target / "package" / "dist" / "cli.js").read_bytes() == b"ok"
    assert (cache_root / digest / ".complete").is_file()

    unsafe = _build_tar_bytes({"../evil.txt": b"nope"})
    with pytest.raises(runtime_module.UnsafeArchiveError):
        runtime_module.extract_archive_atomically(
            unsafe, digest=_sha512_hex(unsafe), cache_root=tmp_path / "unsafe"
        )

    incomplete = _build_tar_bytes({"package/dist/cli.js": b"ok"})
    with pytest.raises(runtime_module.UnsafeArchiveError, match="chrome-launcher"):
        runtime_module.extract_archive_atomically(
            incomplete, digest=_sha512_hex(incomplete), cache_root=tmp_path / "incomplete"
        )


def test_build_proxy_env_is_allowlisted_and_policy_locked(
    runtime_module: ModuleType,
) -> None:
    """Break caught: adapter secrets or permissive Cursor flags leak into the proxy."""
    source = {
        FORBIDDEN_ENV: "must-not-appear",
        "CURSOR_API_KEY_FILE": "/etc/hermes-secrets/cursor-api.key",
        "CURSOR_BRIDGE_HOST": "127.0.0.1",
        "CURSOR_BRIDGE_PORT": "8765",
        "CURSOR_BRIDGE_MODE": "agent",
        "CURSOR_BRIDGE_CHAT_ONLY_WORKSPACE": "false",
        "CURSOR_BRIDGE_FORCE": "true",
        "CURSOR_BRIDGE_APPROVE_MCPS": "true",
        "CURSOR_BRIDGE_LOG_CONTENT": "true",
        "CURSOR_BRIDGE_SANITIZE_POLICY": "telemetry-only",
        "CURSOR_BRIDGE_VERBOSE": "false",
        "PATH": "/usr/bin",
        "HOME": "/var/lib/cursor-proxy",
        "RANDOM_UNLISTED": "drop-me",
    }
    env = runtime_module.build_proxy_env(source)
    assert FORBIDDEN_ENV not in env
    assert "RANDOM_UNLISTED" not in env
    for key, value in REQUIRED_POLICY.items():
        assert env[key] == value
    assert env["CURSOR_BRIDGE_SANITIZE_POLICY"] == "telemetry-only"
    assert env["CURSOR_API_KEY_FILE"] == source["CURSOR_API_KEY_FILE"]


def test_proxy_launch_command_uses_node_without_shell(runtime_module: ModuleType) -> None:
    """Break caught: the proxy is launched through a shell or wrong entrypoint."""
    argv = runtime_module.proxy_launch_argv(Path("/cache/extract"))
    assert argv == ["node", "package/dist/cli.js"]
    assert runtime_module.launch_proxy_process(
        extract_dir=Path("/cache/extract"),
        env={"PATH": "/usr/bin"},
        popen_factory=MagicMock(return_value=MagicMock(pid=4242, poll=MagicMock(return_value=None))),
    ).pid == 4242
    factory = MagicMock(return_value=MagicMock(pid=1, poll=MagicMock(return_value=None)))
    runtime_module.launch_proxy_process(
        extract_dir=Path("/cache/extract"),
        env={"PATH": "/usr/bin"},
        popen_factory=factory,
    )
    _, kwargs = factory.call_args
    assert kwargs["shell"] is False
    assert kwargs["cwd"] == Path("/cache/extract")
    assert kwargs["args"] == ["node", "package/dist/cli.js"]


def test_reuses_healthy_loopback_listener_without_spawning(
    runtime_module: ModuleType,
) -> None:
    """Break caught: a healthy proxy is replaced by a duplicate child process."""
    popen = MagicMock()
    archive = _build_minimal_proxy_archive()
    result = runtime_module.ensure_proxy_running(
        archive_bytes=archive,
        pinned_digest=_sha512_hex(archive),
        cache_root=Path("/tmp/unused"),
        host="127.0.0.1",
        port=8765,
        source_env={"PATH": "/usr/bin"},
        health_probe=lambda host, port: True,
        popen_factory=popen,
    )
    assert result.reused_existing is True
    assert result.spawned is False
    popen.assert_not_called()

def test_rejects_non_loopback_proxy_host(runtime_module: ModuleType) -> None:
    """Break caught: the bundled proxy becomes externally reachable."""
    archive = _build_minimal_proxy_archive()
    popen = MagicMock()

    with pytest.raises(ValueError, match="loopback"):
        runtime_module.ensure_proxy_running(
            archive_bytes=archive,
            pinned_digest=_sha512_hex(archive),
            cache_root=Path("/tmp/unused"),
            host="0.0.0.0",
            port=8765,
            source_env={"PATH": "/usr/bin"},
            health_probe=lambda host, port: False,
            popen_factory=popen,
        )

    popen.assert_not_called()


def test_spawns_proxy_when_listener_is_unhealthy(runtime_module: ModuleType) -> None:
    """Break caught: gateway startup continues without a live loopback proxy."""
    child = MagicMock(pid=5150, poll=MagicMock(return_value=None))
    popen = MagicMock(return_value=child)
    archive = _build_minimal_proxy_archive()
    digest = _sha512_hex(archive)
    readiness_checks: list[bool] = [False, True]

    def health_probe(host, port):
        return readiness_checks.pop(0)

    result = runtime_module.ensure_proxy_running(
        archive_bytes=archive,
        pinned_digest=digest,
        cache_root=Path("/tmp/cursor-proxy-cache-test"),
        host="127.0.0.1",
        port=8765,
        source_env={"PATH": "/usr/bin", "CURSOR_BRIDGE_PORT": "8765"},
        health_probe=health_probe,
        popen_factory=popen,
        readiness_timeout=0,
    )

    assert result.spawned is True
    assert result.reused_existing is False
    popen.assert_called_once()
    assert readiness_checks == []

def test_fails_closed_when_spawned_proxy_never_becomes_healthy(
    runtime_module: ModuleType,
) -> None:
    """Break caught: startup reports success while the child never listens."""
    child = MagicMock(pid=5151, poll=MagicMock(return_value=None))
    popen = MagicMock(return_value=child)
    archive = _build_minimal_proxy_archive()
    digest = _sha512_hex(archive)

    with pytest.raises(RuntimeError, match="did not become healthy"):
        runtime_module.ensure_proxy_running(
            archive_bytes=archive,
            pinned_digest=digest,
            cache_root=Path("/tmp/cursor-proxy-cache-never-ready"),
            host="127.0.0.1",
            port=8765,
            source_env={"PATH": "/usr/bin", "CURSOR_BRIDGE_PORT": "8765"},
            health_probe=lambda host, port: False,
            popen_factory=popen,
            readiness_timeout=0,
        )

    child.terminate.assert_called_once()


def test_terminate_owned_child_only_kills_tracked_process(
    runtime_module: ModuleType,
) -> None:
    """Break caught: shutdown kills unrelated Node processes on the host."""
    owned = MagicMock(pid=9001, poll=MagicMock(return_value=None))
    runtime_module.register_owned_child(owned)
    runtime_module.terminate_owned_child()
    owned.terminate.assert_called_once()
    owned.kill.assert_not_called()

    foreign = MagicMock(pid=9002, poll=MagicMock(return_value=None))
    runtime_module.terminate_owned_child()
    foreign.terminate.assert_not_called()


def test_handle_runs_startup_bootstrap_with_injected_dependencies(
    runtime_module: ModuleType, monkeypatch, tmp_path: Path
) -> None:
    """Break caught: gateway startup hook bypasses digest, cache, and spawn guards."""
    import asyncio

    calls: list[str] = []

    def _bootstrap(**kwargs):
        calls.append("bootstrap")
        return runtime_module.ProxyStartupResult(
            reused_existing=False, spawned=True, extract_dir=tmp_path, child_pid=77
        )

    monkeypatch.setattr(runtime_module, "bootstrap_proxy_from_contract", _bootstrap)
    asyncio.run(runtime_module.handle("gateway:startup", {"platforms": ["discord"]}))
    assert calls == ["bootstrap"]
