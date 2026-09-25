from __future__ import annotations

"""Typed, vault-scoped Obsidian note tools.

The plugin deliberately does not run git.  Hermes can use the sync operation as
an explicit hand-off to an approved official integration, but this package must
never claim that a pull, commit, or push happened locally.
"""

import os
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from tools.registry import tool_error, tool_result

_COMMON = {"type": "object", "additionalProperties": False}
SCHEMAS: dict[str, dict[str, Any]] = {
    "librarian_note_create": {
        **_COMMON,
        "description": "Create a UTF-8 Markdown note below the configured Obsidian vault.",
        "required": ["path", "content"],
        "properties": {
            "path": {"type": "string", "minLength": 1, "maxLength": 1024},
            "content": {"type": "string", "maxLength": 4_000_000},
        },
    },
    "librarian_note_read": {
        **_COMMON,
        "description": "Read one UTF-8 note below the configured Obsidian vault.",
        "required": ["path"],
        "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 1024}},
    },
    "librarian_note_update": {
        **_COMMON,
        "description": "Replace one UTF-8 note below the configured Obsidian vault.",
        "required": ["path", "content"],
        "properties": {
            "path": {"type": "string", "minLength": 1, "maxLength": 1024},
            "content": {"type": "string", "maxLength": 4_000_000},
        },
    },
    "librarian_note_delete": {
        **_COMMON,
        "description": "Delete one note below the configured Obsidian vault.",
        "required": ["path"],
        "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 1024}},
    },
    "librarian_sync": {
        **_COMMON,
        "description": "Request an official vault Git sync operation; local execution is not provided.",
        "required": ["action"],
        "properties": {
            "action": {"type": "string", "enum": ["pull", "commit", "push"]},
        },
    },
}


def _vault() -> Path:
    configured = os.getenv("OBSIDIAN_VAULT", "").strip()
    if not configured:
        raise ValueError("OBSIDIAN_VAULT is required")
    vault = Path(configured)
    if "\x00" in configured:
        raise ValueError("vault path contains a NUL byte")
    # The vault itself may be provisioned by deployment, but never silently
    # create a missing root from an LLM request.
    if not vault.exists() or not vault.is_dir():
        raise ValueError("configured Obsidian vault is unavailable")
    return vault.resolve()


def _safe_path(raw: Any, *, must_exist: bool = False) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("note path is required")
    value = raw.strip()
    if "\x00" in value:
        raise ValueError("note path contains a NUL byte")
    # Path semantics differ when a Windows-shaped path is supplied to a POSIX
    # test runner.  Reject both forms before using the host Path implementation.
    windows = PureWindowsPath(value)
    posix = PurePosixPath(value.replace("\\", "/"))
    if windows.is_absolute() or windows.drive or posix.is_absolute():
        raise ValueError("note path must be relative to OBSIDIAN_VAULT")
    if any(part == ".." for part in posix.parts):
        raise ValueError("note path escapes OBSIDIAN_VAULT")

    vault = _vault()
    candidate = (vault / Path(value)).resolve(strict=False)
    try:
        candidate.relative_to(vault)
    except ValueError as exc:
        raise ValueError("note path escapes OBSIDIAN_VAULT") from exc
    if must_exist and (not candidate.exists() or not candidate.is_file()):
        raise ValueError("note does not exist")
    return candidate


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise


def _note_create(args: dict[str, Any], **_: Any) -> str:
    path = _safe_path(args.get("path"))
    if path.exists():
        return tool_error("note already exists", status="denied", success=False)
    content = args.get("content")
    if not isinstance(content, str):
        return tool_error("content must be a string", status="denied", success=False)
    _atomic_write(path, content)
    return tool_result({"success": True, "status": "completed", "path": path.relative_to(_vault()).as_posix()})


def _note_read(args: dict[str, Any], **_: Any) -> str:
    path = _safe_path(args.get("path"), must_exist=True)
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("note is not valid UTF-8") from exc
    return tool_result({"success": True, "status": "completed", "path": path.relative_to(_vault()).as_posix(), "content": content})


def _note_update(args: dict[str, Any], **_: Any) -> str:
    path = _safe_path(args.get("path"), must_exist=True)
    content = args.get("content")
    if not isinstance(content, str):
        return tool_error("content must be a string", status="denied", success=False)
    _atomic_write(path, content)
    return tool_result({"success": True, "status": "completed", "path": path.relative_to(_vault()).as_posix()})


def _note_delete(args: dict[str, Any], **_: Any) -> str:
    path = _safe_path(args.get("path"), must_exist=True)
    path.unlink()
    return tool_result({"success": True, "status": "completed", "path": path.relative_to(_vault()).as_posix()})


def _sync(args: dict[str, Any], **_: Any) -> str:
    action = args.get("action")
    if action not in {"pull", "commit", "push"}:
        return tool_error("sync action is not allowed", status="denied", success=False)
    return tool_result(
        {
            "success": False,
            "status": "unimplemented_official_op",
            "action": action,
            "operation": f"vault_git_{action}",
            "message": "official vault sync integration is not installed",
        }
    )


def _handle(name: str, args: dict[str, Any], **kwargs: Any) -> str:
    try:
        arguments = dict(args or {})
        if name == "librarian_note_create":
            return _note_create(arguments, **kwargs)
        if name == "librarian_note_read":
            return _note_read(arguments, **kwargs)
        if name == "librarian_note_update":
            return _note_update(arguments, **kwargs)
        if name == "librarian_note_delete":
            return _note_delete(arguments, **kwargs)
        if name == "librarian_sync":
            return _sync(arguments, **kwargs)
        return tool_error("unknown librarian operation", status="denied", success=False)
    except (OSError, ValueError, TypeError) as exc:
        return tool_error(str(exc), status="denied", success=False)
    except Exception as exc:  # noqa: BLE001 - plugin boundary
        return tool_error(f"librarian tool failed: {type(exc).__name__}", status="denied", success=False)


def register(ctx) -> None:
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name,
            toolset="secretary_librarian",
            schema=schema,
            handler=lambda args, _name=name, **kwargs: _handle(_name, args, **kwargs),
        )
