from __future__ import annotations

"""Read-only artifact identity tools bounded to ``ARTIFACT_ROOT``.

Artifact bytes remain in the operator-owned store.  The plugin returns only a
small identity/metadata record and never follows a caller-supplied path outside
the configured root.
"""

import hashlib
import mimetypes
import os
import sqlite3
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from tools.registry import tool_error, tool_result

_COMMON = {"type": "object", "additionalProperties": False}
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
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_artifact_registry_path
            ON artifact_registry(relative_path)
            """
        )


def _load_record(artifact_id: str) -> tuple[str, str | None] | None:
    db = _registry_db()
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT relative_path, mime_type FROM artifact_registry WHERE artifact_id = ?",
            (artifact_id,),
        ).fetchone()
    if row is None:
        return None
    return str(row["relative_path"]), row["mime_type"]


def _save_record(
    artifact_id: str, relative_path: str, mime_type: str | None
) -> None:
    _init_registry()
    db = _registry_db()
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            INSERT INTO artifact_registry (artifact_id, relative_path, mime_type)
            VALUES (?, ?, ?)
            ON CONFLICT(artifact_id) DO UPDATE SET
                relative_path = excluded.relative_path,
                mime_type = excluded.mime_type,
                registered_at = datetime('now')
            """,
            (artifact_id, relative_path, mime_type),
        )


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


def _metadata(path: Path, supplied_id: str | None = None, mime_type: str | None = None) -> dict[str, Any]:
    root = _root()
    relative = path.relative_to(root).as_posix()
    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise ValueError("artifact cannot be read") from exc
    content_hash = f"sha256:{hashlib.sha256(payload).hexdigest()}"
    artifact_id = supplied_id or _artifact_id(relative)
    if (
        not isinstance(artifact_id, str)
        or not artifact_id
        or len(artifact_id) > 128
        or not all(char.isalnum() or char in "_-" for char in artifact_id)
    ):
        raise ValueError("artifact_id is invalid")
    _save_record(artifact_id, relative, mime_type)
    guessed = mime_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return {
        "success": True,
        "status": "completed",
        "artifact_id": artifact_id,
        "storage_uri": f"artifact-store://{artifact_id}",
        "path": relative,
        "content_hash": content_hash,
        "mime_type": guessed,
        "size_bytes": len(payload),
    }


def _register(args: dict[str, Any], **_: Any) -> str:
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
    return tool_result(_metadata(path, artifact_id, mime_type))

def _resolve(args: dict[str, Any], **_: Any) -> str:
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
        return tool_result(_metadata(path, supplied_id, mime_type))
    if supplied_path is None:
        return tool_error("artifact_id or path is required", status="denied", success=False)
    return tool_result(_metadata(_safe_path(supplied_path)))


def _handle(name: str, args: dict[str, Any], **kwargs: Any) -> str:
    try:
        arguments = dict(args or {})
        if name == "artifact_register":
            return _register(arguments, **kwargs)
        if name == "artifact_resolve":
            return _resolve(arguments, **kwargs)
        return tool_error("unknown artifact operation", status="denied", success=False)
    except (OSError, ValueError, TypeError) as exc:
        return tool_error(str(exc), status="denied", success=False)
    except Exception as exc:  # noqa: BLE001 - plugin boundary
        return tool_error(f"artifact tool failed: {type(exc).__name__}", status="denied", success=False)


def register(ctx) -> None:
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name,
            toolset="secretary_artifact_workspace",
            schema=schema,
            handler=lambda args, _name=name, **kwargs: _handle(_name, args, **kwargs),
        )
