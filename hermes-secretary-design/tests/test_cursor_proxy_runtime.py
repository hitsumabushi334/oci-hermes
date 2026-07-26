"""Security and lifecycle contract tests for the Cursor proxy gateway hook."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import logging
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
PROVIDER_AVAILABILITY_PY = ROOT / "cursor" / "provider_availability.py"
TIMEOUT_CONTRACT_PY = ROOT / "cursor" / "timeout_contract.py"
DIGEST_FILE = RUNTIME_DIR / "proxy" / "archive.sha512"
ARCHIVE_NAME = "cursor-api-proxy-runtime-1.2.0.tgz"
ARCHIVE_PATH = RUNTIME_DIR / "proxy" / ARCHIVE_NAME

FORBIDDEN_ENV = "HERMES_CURSOR_ADAPTER_KEY"
SECRET_VALUE = "cursor-secret-key-value"
REQUIRED_POLICY = {
    "CURSOR_BRIDGE_HOST": "127.0.0.1",
    "CURSOR_BRIDGE_MODE": "ask",
    "CURSOR_BRIDGE_CHAT_ONLY_WORKSPACE": "true",
    "CURSOR_BRIDGE_FORCE": "false",
    "CURSOR_BRIDGE_APPROVE_MCPS": "false",
    "CURSOR_BRIDGE_LOG_CONTENT": "false",
}


def _load_module(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_runtime_module(name: str = "cursor_proxy_runtime_test") -> ModuleType:
    return _load_module(HANDLER_PY, name)


def _load_provider_availability_module(name: str = "cursor_provider_availability_test") -> ModuleType:
    return _load_module(PROVIDER_AVAILABILITY_PY, name)


def _load_timeout_contract_module(name: str = "cursor_timeout_contract_test") -> ModuleType:
    return _load_module(TIMEOUT_CONTRACT_PY, name)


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
            "package/dist/lib/workspace.js": b"const minimalConfig = { permissions: { allow: [], deny: [] }, };",
            "package/dist/lib/acp-client.js": (
                b"export function resolveAcpModelConfigValue(displayName, availableModels) {\n"
                b"    if (!availableModels?.length)\n"
                b"        return displayName;\n"
                b"    const hit = availableModels.find((m) => m.name === displayName);\n"
                b"    if (!hit) {\n"
                b"        debugAcp(\"ACP model: no catalog match for display name %j; falling back to default[]\", displayName);\n"
                b"        return \"default[]\";\n"
                b"    }\n"
                b"    return hit.modelId;\n"
                b"}\n"
            ),
            "package/node_modules/chrome-launcher/package.json": b"{}",
        }
    )


def _write_key_file(path: Path, secret: str = SECRET_VALUE) -> Path:
    path.write_text(f"{secret}\n", encoding="utf-8")
    return path


def _source_env_with_key(tmp_path: Path, **extra: str) -> dict[str, str]:
    key_file = _write_key_file(tmp_path / "cursor-api.key")
    env = {
        "PATH": "/usr/bin",
        "CURSOR_API_KEY_FILE": str(key_file),
        "CURSOR_BRIDGE_PORT": "8765",
    }
    env.update(extra)
    return env


def _models_payload(*model_ids: str) -> bytes:
    return json.dumps(
        {
            "object": "list",
            "data": [{"id": model_id, "object": "model"} for model_id in model_ids],
        }
    ).encode("utf-8")


class _FakeHealthResponse:
    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status = status
        self.headers = headers
        self._body = body

    def getcode(self) -> int:
        return self.status

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False




ADAPTER_PATH = ROOT / "cursor" / "adapter.py"


@pytest.fixture
def adapter_module() -> ModuleType:
    return _load_module(ADAPTER_PATH, f"cursor_adapter_runtime_{id(object())}")


@pytest.fixture
def runtime_module() -> ModuleType:
    return _load_runtime_module(f"cursor_proxy_runtime_{id(object())}")


@pytest.fixture
def provider_availability_module() -> ModuleType:
    return _load_provider_availability_module(
        f"cursor_provider_availability_{id(object())}"
    )


@pytest.fixture
def timeout_contract_module() -> ModuleType:
    return _load_timeout_contract_module(f"cursor_timeout_contract_{id(object())}")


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
    assert "package/dist/lib/workspace.js" in names
    assert "package/dist/lib/acp-client.js" in names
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


def test_native_tool_policy_patches_runtime_workspace_config(
    runtime_module: ModuleType, tmp_path: Path
) -> None:
    workspace_module = tmp_path / "package" / "dist" / "lib" / "workspace.js"
    workspace_module.parent.mkdir(parents=True)
    workspace_module.write_text(
        "const minimalConfig = { permissions: { allow: [], deny: [] }, };",
        encoding="utf-8",
    )

    patched = runtime_module.enforce_native_tool_deny_policy(tmp_path)

    text = patched.read_text(encoding="utf-8")
    assert runtime_module.NATIVE_TOOL_POLICY_MARKER in text
    assert '"Read(**)"' in text
    assert '"Glob(**)"' in text
    assert '"Grep(**)"' in text
    assert '"Write(**)"' in text
    assert '"Shell(*)"' in text
    assert runtime_module.enforce_native_tool_deny_policy(tmp_path) == patched


def test_native_tool_policy_fails_closed_when_runtime_shape_changes(
    runtime_module: ModuleType, tmp_path: Path
) -> None:
    workspace_module = tmp_path / "package" / "dist" / "lib" / "workspace.js"
    workspace_module.parent.mkdir(parents=True)
    workspace_module.write_text("const unsupported = true;", encoding="utf-8")

    with pytest.raises(runtime_module.UnsafeArchiveError, match="policy shape"):
        runtime_module.enforce_native_tool_deny_policy(tmp_path)


def test_build_adapter_env_forwards_only_adapter_contract_and_scrubs_cursor_keys(
    runtime_module: ModuleType, tmp_path: Path
) -> None:
    key_file = tmp_path / "adapter.key"
    key_file.write_text("adapter-secret\\n", encoding="utf-8")
    env = runtime_module.build_adapter_env(
        {
            "PATH": "C:\\\\Windows\\System32",
            "HERMES_CURSOR_ADAPTER_KEY_FILE": str(key_file),
            "HERMES_CURSOR_ADAPTER_PORT": "8764",
            "CURSOR_API_KEY": "must-not-forward",
            "CURSOR_AUTH_TOKEN": "must-not-forward",
            "CURSOR_API_KEY_FILE": "must-not-forward",
            "RANDOM_UNLISTED": "drop-me",
        }
    )

    assert env["HERMES_CURSOR_ADAPTER_KEY_FILE"] == str(key_file)
    assert env["HERMES_CURSOR_ADAPTER_PORT"] == "8764"
    assert "CURSOR_API_KEY" not in env
    assert "CURSOR_AUTH_TOKEN" not in env
    assert "CURSOR_API_KEY_FILE" not in env
    assert "RANDOM_UNLISTED" not in env


def test_build_proxy_env_injects_child_auth_from_key_file(
    runtime_module: ModuleType, tmp_path: Path
) -> None:
    """Break caught: the proxy child starts without CURSOR_API_KEY and CURSOR_AUTH_TOKEN."""
    source = _source_env_with_key(tmp_path)
    env = runtime_module.build_proxy_env(source)
    assert env["CURSOR_API_KEY"] == SECRET_VALUE
    assert env["CURSOR_AUTH_TOKEN"] == SECRET_VALUE
    assert env["CURSOR_API_KEY_FILE"] == source["CURSOR_API_KEY_FILE"]


def test_build_proxy_env_is_allowlisted_and_policy_locked(
    runtime_module: ModuleType, tmp_path: Path
) -> None:
    """Break caught: adapter secrets or permissive Cursor flags leak into the proxy."""
    source = _source_env_with_key(
        tmp_path,
        **{
            FORBIDDEN_ENV: "must-not-appear",
            "HERMES_CURSOR_ADAPTER_KEY_FILE": "/etc/hermes-secrets/cursor-adapter.key",
            "CURSOR_AGENT_BIN": r"C:\Users\issho\AppData\Local\cursor-agent\agent.cmd",
            "CURSOR_BRIDGE_HOST": "127.0.0.1",
            "CURSOR_BRIDGE_MODE": "agent",
            "CURSOR_BRIDGE_CHAT_ONLY_WORKSPACE": "false",
            "CURSOR_BRIDGE_FORCE": "true",
            "CURSOR_BRIDGE_APPROVE_MCPS": "true",
            "CURSOR_BRIDGE_LOG_CONTENT": "true",
            "CURSOR_BRIDGE_SANITIZE_POLICY": "telemetry-only",
            "CURSOR_BRIDGE_VERBOSE": "false",
            "HOME": "/var/lib/cursor-proxy",
            "RANDOM_UNLISTED": "drop-me",
        },
    )
    env = runtime_module.build_proxy_env(source)
    assert FORBIDDEN_ENV not in env
    assert "HERMES_CURSOR_ADAPTER_KEY_FILE" not in env
    assert "RANDOM_UNLISTED" not in env
    for key, value in REQUIRED_POLICY.items():
        assert env[key] == value
    assert env["CURSOR_BRIDGE_SANITIZE_POLICY"] == "telemetry-only"
    assert env["CURSOR_BRIDGE_USE_ACP"] == "true"
    assert env["CURSOR_AGENT_BIN"].endswith(r"cursor-agent\agent.cmd")


@pytest.mark.parametrize(
    ("file_contents", "expected_match"),
    [
        ("", "empty"),
        ("   \n", "empty"),
    ],
)
def test_build_proxy_env_rejects_empty_key_file(
    runtime_module: ModuleType,
    tmp_path: Path,
    file_contents: str,
    expected_match: str,
) -> None:
    """Break caught: the proxy starts with a blank Cursor API key file."""
    key_file = tmp_path / "empty.key"
    key_file.write_text(file_contents, encoding="utf-8")
    with pytest.raises(runtime_module.CursorApiKeyError, match=expected_match):
        runtime_module.build_proxy_env(
            {"CURSOR_API_KEY_FILE": str(key_file), "PATH": "/usr/bin"}
        )


def test_build_proxy_env_rejects_missing_key_file(
    runtime_module: ModuleType, tmp_path: Path
) -> None:
    """Break caught: startup continues when CURSOR_API_KEY_FILE is absent."""
    missing = tmp_path / "missing.key"
    with pytest.raises(runtime_module.CursorApiKeyError, match="not found"):
        runtime_module.build_proxy_env(
            {"CURSOR_API_KEY_FILE": str(missing), "PATH": "/usr/bin"}
        )


def test_auth_failures_do_not_leak_secret_in_exception_or_logs(
    runtime_module: ModuleType, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Break caught: Cursor API key material appears in failure messages or logs."""
    key_file = _write_key_file(tmp_path / "secret.key")
    key_file.write_text("\n", encoding="utf-8")
    caplog.set_level(logging.ERROR)
    with pytest.raises(runtime_module.CursorApiKeyError) as exc_info:
        runtime_module.build_proxy_env({"CURSOR_API_KEY_FILE": str(key_file), "PATH": "/usr/bin"})
    assert SECRET_VALUE not in str(exc_info.value)
    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert SECRET_VALUE not in joined


@pytest.mark.parametrize(
    ("raw_value", "expected_match"),
    [
        ("abc", "positive integer"),
        ("0", "positive integer"),
        ("-1", "positive integer"),
        ("900001", "900000"),
    ],
)
def test_bridge_timeout_allowlist_rejects_invalid_values(
    runtime_module: ModuleType, tmp_path: Path, raw_value: str, expected_match: str
) -> None:
    """Break caught: invalid CURSOR_BRIDGE_TIMEOUT_MS values are silently accepted."""
    source = _source_env_with_key(tmp_path, CURSOR_BRIDGE_TIMEOUT_MS=raw_value)
    with pytest.raises(ValueError, match=expected_match):
        runtime_module.build_proxy_env(source)


def test_bridge_timeout_allowlist_forwards_valid_value(
    runtime_module: ModuleType, tmp_path: Path
) -> None:
    """Break caught: a valid explicit CURSOR_BRIDGE_TIMEOUT_MS is not injected for the child."""
    source = _source_env_with_key(tmp_path, CURSOR_BRIDGE_TIMEOUT_MS="900000")
    env = runtime_module.build_proxy_env(source)
    assert env["CURSOR_BRIDGE_TIMEOUT_MS"] == "900000"


def test_acp_model_policy_preserves_requested_wire_model_id(
    runtime_module: ModuleType, tmp_path: Path
) -> None:
    """The ACP resolver must match Cursor wire IDs, not only display names."""
    module_path = tmp_path / "package" / "dist" / "lib" / "acp-client.js"
    module_path.parent.mkdir(parents=True)
    module_path.write_text(
        "export function resolveAcpModelConfigValue(displayName, availableModels) {\n"
        "    if (!availableModels?.length)\n"
        "        return displayName;\n"
        "    const hit = availableModels.find((m) => m.name === displayName);\n"
        "    if (!hit) {\n"
        "        debugAcp(\"ACP model: no catalog match for display name %j; falling back to default[]\", displayName);\n"
        "        return \"default[]\";\n"
        "    }\n"
        "    return hit.modelId;\n"
        "}\n",
        encoding="utf-8",
    )

    patched = runtime_module.enforce_acp_model_id_policy(tmp_path)
    source = patched.read_text(encoding="utf-8")

    assert runtime_module.ACP_MODEL_POLICY_MARKER in source
    assert "m.modelId === requested" in source
    assert "m.displayModelId === requested" in source
    assert "return displayName;" in source


@pytest.mark.parametrize(
    ("extra", "expected_turn", "expected_bridge"),
    [
        ({}, 900, "900000"),
        ({"HERMES_CURSOR_MAX_TURN_SECONDS": "900"}, 900, "900000"),
        ({"HERMES_CURSOR_MAX_TURN_SECONDS": "300"}, 300, "300000"),
        ({"HERMES_CURSOR_MAX_TURN_SECONDS": "300", "CURSOR_BRIDGE_TIMEOUT_MS": "300000"}, 300, "300000"),
    ],
)
def test_build_proxy_env_derives_and_injects_bridge_timeout_ms(
    runtime_module: ModuleType,
    adapter_module: ModuleType,
    tmp_path: Path,
    extra: dict[str, str],
    expected_turn: int,
    expected_bridge: str,
) -> None:
    """Break caught: omitted CURSOR_BRIDGE_TIMEOUT_MS leaves the proxy child without a paired bridge timeout."""
    source = _source_env_with_key(tmp_path, **extra)
    env = runtime_module.build_proxy_env(source)
    adapter_env = {**source, "HERMES_CURSOR_ADAPTER_KEY": "adapter-secret"}
    config = adapter_module.AdapterConfig.from_env(adapter_env)
    assert config.max_turn_seconds == expected_turn
    assert env["CURSOR_BRIDGE_TIMEOUT_MS"] == expected_bridge


@pytest.mark.parametrize(
    "extra",
    [
        {"HERMES_CURSOR_MAX_TURN_SECONDS": "900", "CURSOR_BRIDGE_TIMEOUT_MS": "300000"},
        {"HERMES_CURSOR_MAX_TURN_SECONDS": "600", "CURSOR_BRIDGE_TIMEOUT_MS": "300000"},
        {"CURSOR_BRIDGE_TIMEOUT_MS": "300000"},
    ],
)
def test_build_proxy_env_rejects_short_proxy_bridge_timeout(
    runtime_module: ModuleType, tmp_path: Path, extra: dict[str, str]
) -> None:
    """Break caught: a proxy bridge timeout shorter than the adapter turn window is accepted."""
    source = _source_env_with_key(tmp_path, **extra)
    with pytest.raises(ValueError, match="CURSOR_BRIDGE_TIMEOUT_MS must be at least"):
        runtime_module.build_proxy_env(source)


def test_timeout_contract_module_is_shared_by_handler(
    runtime_module: ModuleType, timeout_contract_module: ModuleType, tmp_path: Path
) -> None:
    """Break caught: handler timeout validation diverges from cursor/timeout_contract.py."""
    source = _source_env_with_key(tmp_path, HERMES_CURSOR_MAX_TURN_SECONDS="300")
    expected = timeout_contract_module.resolve_timeout_pair(source)
    env = runtime_module.build_proxy_env(source)
    assert env["CURSOR_BRIDGE_TIMEOUT_MS"] == str(expected.bridge_timeout_ms)


@pytest.mark.parametrize(
    ("status", "content_type", "body", "expected"),
    [
        (200, "application/json", _models_payload("cursor-auto"), True),
        (401, "application/json", _models_payload("cursor-auto"), False),
        (403, "application/json", _models_payload("cursor-auto"), False),
        (404, "application/json", _models_payload("cursor-auto"), False),
        (429, "application/json", _models_payload("cursor-auto"), False),
        (200, "text/html", b"<html>not-json</html>", False),
        (200, "application/json", b"{not-json", False),
        (200, "application/json", json.dumps({"object": "list", "data": []}).encode(), False),
        (
            200,
            "application/json",
            json.dumps({"object": "page", "data": [{"id": "cursor-auto"}]}).encode(),
            False,
        ),
        (
            200,
            "application/json",
            json.dumps({"object": "list", "data": [{"id": ""}]}).encode(),
            False,
        ),
    ],
)
def test_probe_loopback_health_matrix(
    runtime_module: ModuleType,
    status: int,
    content_type: str,
    body: bytes,
    expected: bool,
) -> None:
    """Break caught: foreign HTTP services or malformed catalogs count as healthy."""

    def opener(url, timeout=0):
        return _FakeHealthResponse(status, {"Content-Type": content_type}, body)

    assert (
        runtime_module.probe_loopback_health("127.0.0.1", 8765, opener=opener) is expected
    )


def test_probe_loopback_health_can_require_expected_model(
    runtime_module: ModuleType,
) -> None:
    """Break caught: a healthy listener without the expected model id is accepted."""

    def opener(url, timeout=0):
        return _FakeHealthResponse(
            200,
            {"Content-Type": "application/json"},
            _models_payload("foreign-model"),
        )

    assert runtime_module.probe_loopback_health("127.0.0.1", 8765, opener=opener) is True
    assert (
        runtime_module.probe_loopback_health(
            "127.0.0.1",
            8765,
            opener=opener,
            expected_model_ids=frozenset({"cursor-auto"}),
        )
        is False
    )


def test_adapter_autostart_is_enabled_by_contract_key_or_flag(runtime_module: ModuleType) -> None:
    assert runtime_module.adapter_autostart_requested({"HERMES_CURSOR_ADAPTER_KEY_FILE": "key"}) is True
    assert runtime_module.adapter_autostart_requested({"HERMES_CURSOR_ADAPTER_AUTOSTART": "true"}) is True
    assert runtime_module.adapter_autostart_requested({"HERMES_CURSOR_ADAPTER_KEY_FILE": "key", "HERMES_CURSOR_ADAPTER_AUTOSTART": "false"}) is False


def test_adapter_launch_uses_repository_entrypoint(runtime_module: ModuleType) -> None:
    argv = runtime_module.adapter_launch_argv()
    assert argv[0] == sys.executable
    assert argv[1].endswith("scripts\\hermes_cursor_adapter.py")


def test_adapter_launch_honors_explicit_entrypoint_override(runtime_module: ModuleType) -> None:
    override = ROOT / "scripts" / "hermes_cursor_adapter.py"
    argv = runtime_module.adapter_launch_argv({"HERMES_CURSOR_ADAPTER_SCRIPT": str(override)})
    assert argv == [sys.executable, str(override)]


def test_probe_adapter_health_requires_upstream_ok(runtime_module: ModuleType) -> None:
    def opener(url, timeout=0):
        return _FakeHealthResponse(
            200,
            {"Content-Type": "application/json"},
            json.dumps({"status": "ok", "upstream": "ok"}).encode(),
        )

    assert runtime_module.probe_adapter_health("127.0.0.1", 8764, opener=opener) is True


def test_proxy_launch_command_uses_node_without_shell(
    runtime_module: ModuleType, tmp_path: Path
) -> None:
    """Break caught: the proxy is launched through a shell or wrong entrypoint."""
    argv = runtime_module.proxy_launch_argv(Path("/cache/extract"))
    assert argv == ["node", "package/dist/cli.js"]
    child_env = runtime_module.build_proxy_env(_source_env_with_key(tmp_path))
    assert runtime_module.launch_proxy_process(
        extract_dir=Path("/cache/extract"),
        env=child_env,
        popen_factory=MagicMock(return_value=MagicMock(pid=4242, poll=MagicMock(return_value=None))),
    ).pid == 4242
    factory = MagicMock(return_value=MagicMock(pid=1, poll=MagicMock(return_value=None)))
    runtime_module.launch_proxy_process(
        extract_dir=Path("/cache/extract"),
        env=child_env,
        popen_factory=factory,
    )
    _, kwargs = factory.call_args
    assert kwargs["shell"] is False
    assert kwargs["cwd"] == Path("/cache/extract")
    assert kwargs["args"] == ["node", "package/dist/cli.js"]
    assert kwargs["env"]["CURSOR_API_KEY"] == SECRET_VALUE
    assert kwargs["env"]["CURSOR_AUTH_TOKEN"] == SECRET_VALUE
    assert FORBIDDEN_ENV not in kwargs["env"]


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


def test_rejects_non_loopback_proxy_host(runtime_module: ModuleType, tmp_path: Path) -> None:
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
            source_env=_source_env_with_key(tmp_path),
            health_probe=lambda host, port: False,
            popen_factory=popen,
        )

    popen.assert_not_called()


def test_spawns_proxy_when_listener_is_unhealthy(
    runtime_module: ModuleType, tmp_path: Path
) -> None:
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
        cache_root=tmp_path / "cursor-proxy-cache-test",
        host="127.0.0.1",
        port=8765,
        source_env=_source_env_with_key(tmp_path),
        health_probe=health_probe,
        popen_factory=popen,
        readiness_timeout=0,
    )

    assert result.spawned is True
    assert result.reused_existing is False
    popen.assert_called_once()
    assert readiness_checks == []
    _, kwargs = popen.call_args
    assert kwargs["env"]["CURSOR_API_KEY"] == SECRET_VALUE
    assert kwargs["env"]["CURSOR_AUTH_TOKEN"] == SECRET_VALUE


def test_fails_closed_when_spawned_proxy_never_becomes_healthy(
    runtime_module: ModuleType, tmp_path: Path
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
            cache_root=tmp_path / "cursor-proxy-cache-never-ready",
            host="127.0.0.1",
            port=8765,
            source_env=_source_env_with_key(tmp_path),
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


def test_provider_availability_state_path_resolution(
    provider_availability_module: ModuleType,
) -> None:
    """Break caught: operators cannot predict where alias availability is stored."""
    override = provider_availability_module.resolve_state_path(
        {"HERMES_CURSOR_PROVIDER_AVAILABILITY_FILE": "/tmp/custom.json"}
    )
    assert override == Path("/tmp/custom.json")

    hermes_home = provider_availability_module.resolve_state_path(
        {"HERMES_HOME": "/opt/hermes"}
    )
    assert hermes_home == Path("/opt/hermes/state/cursor-provider-availability.json")

    default_path = provider_availability_module.resolve_state_path({})
    assert default_path.name == "cursor-provider-availability.json"


def test_provider_availability_state_transitions(
    provider_availability_module: ModuleType, tmp_path: Path
) -> None:
    """Break caught: bootstrap success/failure does not update alias availability."""
    state_path = tmp_path / "availability.json"
    unavailable = provider_availability_module.mark_cursor_unavailable(
        reason="cursor-api-proxy did not become healthy",
        path=state_path,
    )
    assert unavailable.available is False
    assert unavailable.reason == "cursor-api-proxy did not become healthy"
    assert unavailable.timestamp.endswith("Z")

    loaded = provider_availability_module.read_cursor_availability(path=state_path)
    assert loaded == unavailable

    available = provider_availability_module.mark_cursor_available(path=state_path)
    assert available.available is True
    assert provider_availability_module.read_cursor_availability(path=state_path) == available


def test_handle_marks_available_on_success_without_raising(
    runtime_module: ModuleType, monkeypatch, tmp_path: Path
) -> None:
    """Break caught: successful bootstrap leaves Cursor aliases marked unavailable."""
    import asyncio

    availability = _load_provider_availability_module(
        f"cursor_provider_availability_handle_success_{id(object())}"
    )
    state_path = tmp_path / "availability.json"
    monkeypatch.setattr(
        runtime_module,
        "_load_provider_availability",
        lambda: availability,
    )
    monkeypatch.setattr(availability, "resolve_state_path", lambda: state_path)

    def _bootstrap(**kwargs):
        return runtime_module.ProxyStartupResult(
            reused_existing=False, spawned=True, extract_dir=tmp_path, child_pid=77
        )

    monkeypatch.setattr(runtime_module, "bootstrap_proxy_from_contract", _bootstrap)
    asyncio.run(runtime_module.handle("gateway:startup", {"platforms": ["discord"]}))
    loaded = availability.read_cursor_availability(path=state_path)
    assert loaded is not None
    assert loaded.available is True


def test_handle_marks_unavailable_on_failure_without_raising_gateway(
    runtime_module: ModuleType, monkeypatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Break caught: proxy bootstrap failure aborts the Gateway instead of fail-closed aliases."""
    import asyncio

    availability = _load_provider_availability_module(
        f"cursor_provider_availability_handle_failure_{id(object())}"
    )
    state_path = tmp_path / "availability.json"
    caplog.set_level(logging.ERROR)
    monkeypatch.setattr(
        runtime_module,
        "_load_provider_availability",
        lambda: availability,
    )
    monkeypatch.setattr(availability, "resolve_state_path", lambda: state_path)

    def _bootstrap(**kwargs):
        raise RuntimeError("cursor-api-proxy did not become healthy")

    monkeypatch.setattr(runtime_module, "bootstrap_proxy_from_contract", _bootstrap)
    asyncio.run(runtime_module.handle("gateway:startup", {"platforms": ["discord"]}))
    loaded = availability.read_cursor_availability(path=state_path)
    assert loaded is not None
    assert loaded.available is False
    assert "did not become healthy" in loaded.reason
    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert SECRET_VALUE not in joined


def test_handle_runs_startup_bootstrap_with_injected_dependencies(
    runtime_module: ModuleType, monkeypatch, tmp_path: Path
) -> None:
    """Break caught: gateway startup hook bypasses digest, cache, and spawn guards."""
    import asyncio

    availability = _load_provider_availability_module(
        f"cursor_provider_availability_handle_bootstrap_{id(object())}"
    )
    state_path = tmp_path / "availability.json"
    calls: list[str] = []
    monkeypatch.setattr(
        runtime_module,
        "_load_provider_availability",
        lambda: availability,
    )
    monkeypatch.setattr(availability, "resolve_state_path", lambda: state_path)

    def _bootstrap(**kwargs):
        calls.append("bootstrap")
        return runtime_module.ProxyStartupResult(
            reused_existing=False, spawned=True, extract_dir=tmp_path, child_pid=77
        )

    monkeypatch.setattr(runtime_module, "bootstrap_proxy_from_contract", _bootstrap)
    asyncio.run(runtime_module.handle("gateway:startup", {"platforms": ["discord"]}))
    assert calls == ["bootstrap"]
