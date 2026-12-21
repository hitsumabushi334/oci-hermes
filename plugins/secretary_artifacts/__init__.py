from __future__ import annotations

"""Artifact identity and General-owned creation bounded to ARTIFACT_ROOT."""

import base64
import csv
import hashlib
import json
import mimetypes
import os
import re
import selectors
import shutil
import sqlite3
import subprocess
import time
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from uuid import uuid4

from tools.registry import tool_error, tool_result

from runtime.artifact_validation import (
    DOCUMENT_MIME_TYPES,
    sensitive_artifact_text,
    validate_artifact_filename,
    validate_document,
)
from runtime.caller import (
    CallerResolutionError,
    dispatch_ids,
    is_root_general_turn,
    resolve_caller_profile,
)
from runtime.escalation import active_routed_turn

_COMMON = {"type": "object", "additionalProperties": False}
_GENERAL_TOOLSET = "secretary_general_artifacts"
_MIB = 1024 * 1024
_MAX_FILE = 10 * _MIB
_MAX_OUTPUT_TOTAL = 20 * _MIB
_MAX_OUTPUT_FILES = 4
_MAX_STREAM = 64 * 1024
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_DEFAULT_IMAGE = "nikolaik/python-nodejs:python3.11-nodejs20"
_OWNER_COLUMNS = {
    "owner_profile": "TEXT",
    "owner_user_id": "TEXT",
    "owner_session_id": "TEXT",
    "content_sha256": "TEXT",
    "size_bytes": "INTEGER",
    "filename": "TEXT",
}
SCHEMAS: dict[str, dict[str, Any]] = {
    "artifact_register": {
        **_COMMON,
        "description": "Register an existing file under ARTIFACT_ROOT without copying its contents.",
        "required": ["path"],
        "properties": {
            "path": {"type": "string", "minLength": 1, "maxLength": 1024},
            "artifact_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,128}$"},
            "mime_type": {"type": "string", "maxLength": 200},
        },
    },
    "artifact_resolve": {
        **_COMMON,
        "description": "Resolve an artifact identity and metadata under ARTIFACT_ROOT.",
        "oneOf": [{"required": ["artifact_id"]}, {"required": ["path"]}],
        "properties": {
            "artifact_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,128}$"},
            "path": {"type": "string", "minLength": 1, "maxLength": 1024},
        },
    },
}
GENERAL_SCHEMAS: dict[str, dict[str, Any]] = {
    "create_text_artifact": {
        **_COMMON,
        "description": "Create a UTF-8 Markdown, text, CSV, or JSON artifact for this request.",
        "required": ["filename", "content"],
        "properties": {
            "filename": {"type": "string", "minLength": 1, "maxLength": 255},
            "content": {"type": "string"},
        },
    },
    "run_general_python_sandbox": {
        **_COMMON,
        "description": "Run Python in isolated Docker. Write artifact files to the working directory.",
        "required": ["code"],
        "properties": {
            "code": {"type": "string", "minLength": 1, "maxLength": 65536},
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 120, "default": 120},
        },
    },
}


def _root() -> Path:
    raw = os.getenv("ARTIFACT_ROOT", "").strip()
    if not raw:
        raise ValueError("ARTIFACT_ROOT is required")
    if "\x00" in raw:
        raise ValueError("artifact root contains a NUL byte")
    root = Path(raw)
    if not root.exists() or not root.is_dir():
        raise ValueError("configured artifact root is unavailable")
    return root.resolve()


def _registry_db() -> Path:
    """Return the artifact identity registry database path.

    Defaults to ``ARTIFACT_ROOT/registry.db`` so identities survive gateway
    restarts.  The directory is created on first write.
    """
    raw = os.getenv("ARTIFACT_REGISTRY_DB", "").strip()
    if raw:
        if "\x00" in raw:
            raise ValueError("artifact registry path contains a NUL byte")
        path = Path(os.path.expandvars(raw)).resolve()
    else:
        path = (_root() / "registry.db").resolve()
    if not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _init_registry() -> None:
    db = _registry_db()
    with sqlite3.connect(db) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS artifact_registry (
                artifact_id TEXT PRIMARY KEY,
                relative_path TEXT NOT NULL,
                mime_type TEXT,
                registered_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        columns = {row[1] for row in conn.execute("PRAGMA table_info(artifact_registry)")}
        for name, kind in _OWNER_COLUMNS.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE artifact_registry ADD COLUMN {name} {kind}")
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_artifact_registry_path
            ON artifact_registry(relative_path)
            """
        )


def _load_record(artifact_id: str) -> tuple[str, str | None] | None:
    _init_registry()
    db = _registry_db()
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            """SELECT relative_path, mime_type FROM artifact_registry
            WHERE artifact_id = ? AND owner_profile IS NOT 'general'""",
            (artifact_id,),
        ).fetchone()
    if row is None:
        return None
    return str(row["relative_path"]), row["mime_type"]


def _save_legacy_record(record: tuple[str, str, str, str | None, str | None, str | None, str, int, str]) -> None:
    _init_registry()
    db = _registry_db()
    with sqlite3.connect(db) as conn:
        result = conn.execute(
            """
            INSERT INTO artifact_registry
                (artifact_id, relative_path, mime_type, owner_profile, owner_user_id,
                 owner_session_id, content_sha256, size_bytes, filename)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(artifact_id) DO UPDATE SET
                relative_path = excluded.relative_path,
                mime_type = excluded.mime_type,
                owner_profile = COALESCE(excluded.owner_profile, artifact_registry.owner_profile),
                owner_user_id = COALESCE(excluded.owner_user_id, artifact_registry.owner_user_id),
                owner_session_id = COALESCE(excluded.owner_session_id, artifact_registry.owner_session_id),
                content_sha256 = excluded.content_sha256,
                size_bytes = excluded.size_bytes,
                filename = excluded.filename,
                registered_at = datetime('now')
            WHERE artifact_registry.owner_profile IS NOT 'general'
            """,
            record,
        )
        if result.rowcount != 1:
            raise ValueError("artifact_id is already registered")


def _safe_path(raw: Any, *, must_exist: bool = True) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("artifact path is required")
    value = raw.strip()
    if "\x00" in value:
        raise ValueError("artifact path contains a NUL byte")
    windows = PureWindowsPath(value)
    posix = PurePosixPath(value.replace("\\", "/"))
    if windows.is_absolute() or windows.drive or posix.is_absolute():
        raise ValueError("artifact path must be relative to ARTIFACT_ROOT")
    if any(part == ".." for part in posix.parts):
        raise ValueError("artifact path escapes ARTIFACT_ROOT")
    root = _root()
    candidate = (root / Path(value)).resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("artifact path escapes ARTIFACT_ROOT") from exc
    if must_exist and (not candidate.exists() or not candidate.is_file()):
        raise ValueError("artifact does not exist")
    return candidate


def _artifact_id(relative_path: str) -> str:
    digest = hashlib.sha256(relative_path.encode("utf-8")).hexdigest()[:32]
    return f"artifact_{digest}"


def _bound_user() -> str | None:
    try:
        from gateway.session_context import (
            bound_session_env,  # pyright: ignore[reportMissingImports]
        )
    except ImportError:
        return None
    return bound_session_env("HERMES_SESSION_ACTOR_ID") or None


def _legacy_owner(kwargs: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    session, _ = dispatch_ids(kwargs)
    try:
        profile = resolve_caller_profile(kwargs)
    except CallerResolutionError:
        profile = "general" if is_root_general_turn(session) else None
    if profile == "general":
        raise ValueError("legacy artifact tools are not available to General")
    return profile, _bound_user(), session or None


def _general_owner(kwargs: dict[str, Any]) -> tuple[str, str, str]:
    session, task = dispatch_ids(kwargs)
    user = _bound_user()
    try:
        profile = resolve_caller_profile(kwargs)
    except CallerResolutionError:
        if not is_root_general_turn(session):
            raise
        profile = "general"
    if profile == "general" and session:
        lease = active_routed_turn(task)
        if lease.get("target") == "general":
            user = lease.get("user_id")
    if profile != "general" or not session or not isinstance(user, str) or not user.strip():
        raise CallerResolutionError("General artifacts require authenticated General requester context")
    if kwargs.get("classification") not in (None, "PUBLIC", "INTERNAL", "CONFIDENTIAL"):
        raise CallerResolutionError("request classification is not permitted")
    return profile, user, session


def _metadata(
    path: Path,
    owner: tuple[str | None, str | None, str | None],
    supplied_id: str | None = None,
    mime_type: str | None = None,
    *,
    save: bool = True,
) -> dict[str, Any]:
    root = _root()
    relative = path.relative_to(root).as_posix()
    if relative.split("/", 1)[0] == "general":
        raise ValueError("General artifacts are not available through legacy tools")
    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise ValueError("artifact cannot be read") from exc
    sha256 = hashlib.sha256(payload).hexdigest()
    artifact_id = supplied_id or _artifact_id(relative)
    if (
        not isinstance(artifact_id, str)
        or not artifact_id
        or len(artifact_id) > 128
        or not all(char.isalnum() or char in "_-" for char in artifact_id)
    ):
        raise ValueError("artifact_id is invalid")
    guessed = mime_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if save:
        _save_legacy_record((artifact_id, relative, guessed, *owner, sha256, len(payload), path.name))
    return {
        "success": True,
        "status": "completed",
        "artifact_id": artifact_id,
        "storage_uri": f"artifact-store://{artifact_id}",
        "path": relative,
        "content_hash": f"sha256:{sha256}",
        "mime_type": guessed,
        "size_bytes": len(payload),
    }


def _register(args: dict[str, Any], **kwargs: Any) -> str:
    owner = _legacy_owner(kwargs)
    path = _safe_path(args.get("path"))
    artifact_id = args.get("artifact_id")
    if artifact_id is not None and (
        not isinstance(artifact_id, str)
        or not artifact_id
        or len(artifact_id) > 128
        or not all(char.isalnum() or char in "_-" for char in artifact_id)
    ):
        return tool_error("artifact_id is invalid", status="denied", success=False)
    mime_type = args.get("mime_type")
    if mime_type is not None and (not isinstance(mime_type, str) or not mime_type.strip()):
        return tool_error("mime_type is invalid", status="denied", success=False)
    return tool_result(_metadata(path, owner, artifact_id, mime_type))


def _resolve(args: dict[str, Any], **kwargs: Any) -> str:
    owner = _legacy_owner(kwargs)
    supplied_id = args.get("artifact_id")
    supplied_path = args.get("path")
    if supplied_id is not None:
        if (
            not isinstance(supplied_id, str)
            or not supplied_id
            or len(supplied_id) > 128
            or not all(char.isalnum() or char in "_-" for char in supplied_id)
        ):
            return tool_error("artifact_id is invalid", status="denied", success=False)
        record = _load_record(supplied_id)
        if record is None:
            return tool_error("artifact is not registered", status="denied", success=False)
        relative_path, mime_type = record
        # Revalidate the path on every resolution so a symlink swap cannot turn
        # a previously approved identity into an outside-root read.
        path = _safe_path(relative_path)
        return tool_result(_metadata(path, owner, supplied_id, mime_type, save=False))
    if supplied_path is None:
        return tool_error("artifact_id or path is required", status="denied", success=False)
    return tool_result(_metadata(_safe_path(supplied_path), owner))


def _filename(value: Any, *, allow_png: bool = False) -> tuple[str, str]:
    filename = validate_artifact_filename(value)
    extension = Path(filename).suffix.lower()
    if allow_png and extension == ".png":
        return filename, "image/png"
    if extension not in DOCUMENT_MIME_TYPES:
        raise ValueError("unsupported artifact extension")
    return filename, DOCUMENT_MIME_TYPES[extension]


def _bounded_setting(name: str, default: int, maximum: int) -> int:
    value = int(os.getenv(name, str(default)))
    if not 1 <= value <= maximum:
        raise ValueError(f"{name} is outside its permitted range")
    return value


@contextmanager
def _artifact_root_fd(root: Path):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root.anchor, flags)
    try:
        for segment in root.parts[1:]:
            child = os.open(segment, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _check_storage_directory(path: Path, root: Path) -> None:
    resolved = path.resolve(strict=True)
    if path.is_symlink() or resolved != path or not resolved.is_dir():
        raise ValueError("artifact directory is not a plain directory")
    resolved.relative_to(root)


@contextmanager
def _general_storage():
    raw = os.getenv("ARTIFACT_ROOT", "").strip()
    if not raw:
        raise ValueError("ARTIFACT_ROOT is required")
    root = Path(os.path.abspath(raw))
    if os.name == "nt":
        _check_storage_directory(root, root)
        general = root / "general"
        general.mkdir(mode=0o700, exist_ok=True)
        _check_storage_directory(general, root)

        def write(artifact_id: str, filename: str, payload: bytes, rollback: ExitStack) -> None:
            directory = general / artifact_id
            directory.mkdir(mode=0o700)
            rollback.callback(directory.rmdir)
            _check_storage_directory(directory, root)
            target = directory / filename
            with target.open("xb") as output:
                rollback.callback(target.unlink)
                output.write(payload)

        yield write
        return

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with _artifact_root_fd(root) as root_fd:
        try:
            os.mkdir("general", mode=0o700, dir_fd=root_fd)
        except FileExistsError:
            pass
        general_fd = os.open("general", flags, dir_fd=root_fd)
        try:
            with ExitStack() as directory_scope:
                def write(artifact_id: str, filename: str, payload: bytes, rollback: ExitStack) -> None:
                    os.mkdir(artifact_id, mode=0o700, dir_fd=general_fd)
                    rollback.callback(os.rmdir, artifact_id, dir_fd=general_fd)
                    directory = os.open(artifact_id, flags, dir_fd=general_fd)
                    directory_scope.callback(os.close, directory)
                    file_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                    with os.fdopen(os.open(filename, file_flags, 0o600, dir_fd=directory), "wb") as output:
                        rollback.callback(os.unlink, filename, dir_fd=directory)
                        output.write(payload)

                yield write
        finally:
            os.close(general_fd)


def _store_general(files: list[tuple[str, str, bytes]], owner: tuple[str, str, str]) -> list[dict[str, Any]]:
    if not files:
        return []
    records = []
    with _general_storage() as write, ExitStack() as rollback:
        _init_registry()
        with sqlite3.connect(_registry_db()) as conn:
            for filename, mime_type, payload in files:
                artifact_id = f"artifact_{uuid4().hex}"
                write(artifact_id, filename, payload, rollback)
                sha256 = hashlib.sha256(payload).hexdigest()
                conn.execute(
                    """INSERT INTO artifact_registry
                       (artifact_id, relative_path, mime_type, owner_profile, owner_user_id,
                        owner_session_id, content_sha256, size_bytes, filename)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (artifact_id, f"general/{artifact_id}/{filename}", mime_type, *owner,
                     sha256, len(payload), filename),
                )
                records.append({
                    "artifact_id": artifact_id,
                    "storage_uri": f"artifact-store://{artifact_id}",
                    "filename": filename,
                    "mime_type": mime_type,
                    "content_hash": f"sha256:{sha256}",
                    "size_bytes": len(payload),
                })
        rollback.pop_all()
    return records


def _create_text(args: dict[str, Any], owner: tuple[str, str, str]) -> str:
    if args.keys() != {"filename", "content"} or not isinstance(args["content"], str):
        raise ValueError("filename and text content are required")
    filename, mime_type = _filename(args["filename"])
    bound = _bounded_setting("GENERAL_MAX_TEXT_INPUT_BYTES", _MIB, _MAX_FILE)
    content = args["content"]
    if len(content) > bound:
        raise ValueError("text input exceeds its size limit")
    payload = content.encode("utf-8")
    if len(payload) > bound:
        raise ValueError("text input exceeds its size limit")
    payload = validate_document(payload, mime_type, sanitize_csv=True)
    if len(payload) > _MAX_FILE:
        raise ValueError("artifact exceeds its size limit")
    artifact, = _store_general([(filename, mime_type, payload)], owner)
    return tool_result({"success": True, "status": "completed", **artifact})


class _SandboxError(ValueError):
    def __init__(self, code: str, **details: Any):
        super().__init__(code)
        self.details = details


def _docker_control(command: list[str], *args: str, env: Mapping[str, str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [*command, *args], env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, check=False,
    )


def _sandbox_docker() -> tuple[list[str], dict[str, str], str]:
    binary = shutil.which("docker")
    if not binary:
        raise _SandboxError("docker_unavailable")
    command = [binary, "--host", "unix:///var/run/docker.sock"]
    env = {"PATH": os.defpath}
    try:
        if _docker_control(command, "info", "--format", "{{.ServerVersion}}", env=env).returncode:
            raise _SandboxError("docker_unavailable")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _SandboxError("docker_unavailable") from exc
    image = os.getenv("GENERAL_SANDBOX_DOCKER_IMAGE", _DEFAULT_IMAGE)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./_:@-]{0,255}", image):
        raise _SandboxError("sandbox_image_unavailable")
    try:
        inspected = _docker_control(
            command, "image", "inspect", "--format", '{{json .Id}} {{json (index .Config "Volumes")}}',
            image, env=env,
        )
        image_id, volumes = inspected.stdout.decode("utf-8").split(maxsplit=1)
        image_id = json.loads(image_id)
        if (
            inspected.returncode or json.loads(volumes)
            or not isinstance(image_id, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id)
        ):
            raise _SandboxError("sandbox_image_unavailable")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise _SandboxError("sandbox_image_unavailable") from exc
    return command, env, image_id


def _sandbox_argv(docker: list[str], image: str, name: str) -> list[str]:
    pids = _bounded_setting("GENERAL_SANDBOX_PIDS_LIMIT", 64, 256)
    memory = _bounded_setting("GENERAL_SANDBOX_MEMORY_MIB", 512, 1024)
    cpus = os.getenv("GENERAL_SANDBOX_CPUS", "1.0")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", cpus) or not 0.1 <= float(cpus) <= 2.0:
        raise ValueError("GENERAL_SANDBOX_CPUS is outside its permitted range")
    runner = Path(__file__).with_name("sandbox_runner.py").read_text(encoding="utf-8")
    quota = (_MAX_OUTPUT_TOTAL + _MIB - 1) // _MIB
    return [
        *docker, "run", "-i", "--rm", "--name", name, "--pull=never", "--log-driver=none",
        "--network=none", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true", f"--pids-limit={pids}",
        f"--memory={memory}m", f"--memory-swap={memory}m", f"--cpus={cpus}",
        "--user=65534:65534", f"--ulimit=fsize={_MAX_FILE}:{_MAX_FILE}",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m",
        f"--tmpfs=/workspace/out:rw,noexec,nosuid,nodev,size={quota}m,mode=1777",
        "-w", "/workspace/out",
        "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "HOME=/tmp", "-e", "MPLCONFIGDIR=/tmp",
        "--entrypoint", "python3", image, "-I", "-c", runner,
        *map(str, (_MAX_OUTPUT_FILES, _MAX_FILE, _MAX_OUTPUT_TOTAL, _MAX_STREAM)),
    ]


def _sandbox_output(files: Any) -> list[tuple[str, str, bytes]]:
    if not isinstance(files, list):
        raise _SandboxError("sandbox_output_invalid")
    if len(files) > _MAX_OUTPUT_FILES:
        raise _SandboxError("sandbox_output_limit")
    artifacts = []
    names: set[str] = set()
    raw_total = total = 0
    for item in files:
        if not isinstance(item, dict) or item.keys() != {"name", "content_b64"}:
            raise _SandboxError("sandbox_output_invalid")
        filename, mime_type = _filename(item["name"], allow_png=True)
        if filename in names:
            raise _SandboxError("sandbox_output_invalid")
        names.add(filename)
        encoded = item["content_b64"]
        if not isinstance(encoded, str):
            raise _SandboxError("sandbox_output_invalid")
        if len(encoded) > 4 * ((_MAX_FILE + 2) // 3):
            raise _SandboxError("sandbox_output_limit")
        payload = base64.b64decode(encoded, validate=True)
        raw_total += len(payload)
        if len(payload) > _MAX_FILE or raw_total > _MAX_OUTPUT_TOTAL:
            raise _SandboxError("sandbox_output_limit")
        if mime_type == "image/png":
            if not payload.startswith(_PNG_MAGIC):
                raise _SandboxError("sandbox_output_invalid")
        else:
            payload = validate_document(payload, mime_type, sanitize_csv=True)
        total += len(payload)
        if len(payload) > _MAX_FILE or total > _MAX_OUTPUT_TOTAL:
            raise _SandboxError("sandbox_output_limit")
        artifacts.append((filename, mime_type, payload))
    return artifacts


def _safe_stream(captured: bytearray, truncated: bool) -> str:
    if truncated:
        return "[TRUNCATED]"
    text = captured.decode("utf-8", errors="replace")
    return "[REDACTED]" if sensitive_artifact_text(text) else text[:_MAX_STREAM]


def _sandbox_capture(proc: subprocess.Popen[bytes], request: bytes, deadline: float) -> bytearray:
    envelope = bytearray()
    max_envelope = 4 * ((_MAX_OUTPUT_TOTAL + 2) // 3) + 12 * _MAX_STREAM + 8192
    with selectors.DefaultSelector() as poller:
        if proc.stdin is None or proc.stdout is None:
            raise _SandboxError("sandbox_execution_failed")
        pending = memoryview(request)
        for stream, event in ((proc.stdin, selectors.EVENT_WRITE), (proc.stdout, selectors.EVENT_READ)):
            os.set_blocking(stream.fileno(), False)
            poller.register(stream, event)
        while poller.get_map() or proc.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _SandboxError("sandbox_timeout")
            if not poller.get_map():
                time.sleep(min(0.1, remaining))
                continue
            for key, event in poller.select(min(0.1, remaining)):
                if event == selectors.EVENT_WRITE:
                    pending = pending[os.write(key.fd, pending):]
                    if not pending:
                        poller.unregister(key.fileobj)
                        proc.stdin.close()
                else:
                    chunk = os.read(key.fd, 16384)
                    if not chunk:
                        poller.unregister(key.fileobj)
                    elif len(envelope) + len(chunk) > max_envelope:
                        raise _SandboxError("sandbox_output_limit")
                    else:
                        envelope.extend(chunk)
    if proc.wait():
        raise _SandboxError("sandbox_execution_failed")
    return envelope


def _execute_sandbox(argv: list[str], env: dict[str, str], request: bytes, timeout: int) -> bytearray:
    deadline = time.monotonic() + timeout
    try:
        with subprocess.Popen(
            argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ) as proc:
            try:
                return _sandbox_capture(proc, request, deadline)
            except BaseException:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                raise
    except (OSError, subprocess.SubprocessError) as exc:
        raise _SandboxError("sandbox_execution_failed") from exc


def _run_sandbox(args: dict[str, Any], owner: tuple[str, str, str]) -> str:
    code = args.get("code")
    timeout = args.get("timeout_seconds", 120)
    if (
        args.keys() - {"code", "timeout_seconds"}
        or not isinstance(code, str) or not 1 <= len(code) <= 65536 or "\x00" in code
        or type(timeout) is not int or not 1 <= timeout <= 120
    ):
        raise ValueError("invalid sandbox code or timeout")
    if sensitive_artifact_text(code):
        raise ValueError("sandbox code has sensitive text")
    docker, env, image = _sandbox_docker()
    name = f"general-sandbox-{uuid4().hex}"
    argv = _sandbox_argv(docker, image, name)
    try:
        envelope = _execute_sandbox(argv, env, json.dumps({"code": code}).encode("ascii"), timeout)
        try:
            result = json.loads(envelope)
            if not isinstance(result, dict) or type(result.get("exit_code")) is not int:
                raise ValueError("invalid sandbox envelope")
            stdout, stderr = (
                _safe_stream(bytearray(result[key], "utf-8"), len(result[key].encode("utf-8")) > _MAX_STREAM)
                for key in ("stdout", "stderr")
            )
            exit_code = result["exit_code"]
            if exit_code:
                raise _SandboxError("sandbox_execution_failed", exit_code=exit_code, stdout=stdout, stderr=stderr)
            if "error" in result:
                raise _SandboxError(
                    "sandbox_output_limit" if result["error"] == "sandbox_output_limit" else "sandbox_output_invalid"
                )
            files = _sandbox_output(result["files"])
        except _SandboxError:
            raise
        except (KeyError, TypeError, ValueError, csv.Error, RecursionError) as exc:
            raise _SandboxError("sandbox_output_invalid") from exc
        artifacts = _store_general(files, owner)
    except BaseException:
        try:
            _docker_control(docker, "rm", "-f", name, env=env)
        except (OSError, subprocess.TimeoutExpired):
            pass
        raise
    return tool_result({
        "success": True, "status": "completed", "exit_code": 0,
        "stdout": stdout, "stderr": stderr, "artifacts": artifacts,
    })


def _handle(name: str, args: dict[str, Any], **kwargs: Any) -> str:
    try:
        arguments = dict(args or {})
        if name == "artifact_register":
            return _register(arguments, **kwargs)
        if name == "artifact_resolve":
            return _resolve(arguments, **kwargs)
        if name == "create_text_artifact":
            return _create_text(arguments, _general_owner(kwargs))
        if name == "run_general_python_sandbox":
            return _run_sandbox(arguments, _general_owner(kwargs))
        return tool_error("unknown artifact operation", status="denied", success=False)
    except _SandboxError as exc:
        return tool_error(str(exc), status="denied", success=False, **exc.details)
    except (CallerResolutionError, csv.Error, UnicodeError, RecursionError):
        return tool_error("invalid or unauthorized artifact request", status="denied", success=False)
    except (OSError, ValueError, TypeError) as exc:
        message = "invalid or unavailable artifact request" if name in GENERAL_SCHEMAS else str(exc)
        return tool_error(message, status="denied", success=False)
    except Exception as exc:  # noqa: BLE001 - plugin boundary
        return tool_error(f"artifact tool failed: {type(exc).__name__}", status="denied", success=False)


def register(ctx) -> None:
    for name, schema in (SCHEMAS | GENERAL_SCHEMAS).items():
        is_general = name in GENERAL_SCHEMAS
        if is_general:
            description = schema["description"]
            schema = {
                "description": description,
                "parameters": {key: value for key, value in schema.items() if key != "description"},
            }
        ctx.register_tool(
            name=name,
            toolset=_GENERAL_TOOLSET if is_general else "secretary_artifact_workspace",
            schema=schema,
            handler=lambda args, _name=name, **kwargs: _handle(_name, args, **kwargs),
        )
