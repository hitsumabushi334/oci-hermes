from __future__ import annotations

"""Vault-scoped Obsidian note tools with git-based librarian_sync."""

import hashlib
import os
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Iterator

from tools.registry import tool_error, tool_result

from runtime.redact import redact_text

_LOCK_NAME = ".librarian.lock"
_LOCK_STALE_SECONDS = 120
_GIT_TIMEOUT = 60
_MAX_MESSAGE_LEN = 200
_UNMERGED_CODES = {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) == 0:
                return False
            return int(exit_code.value) == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_lock_owner(lock_path: Path) -> int | None:
    try:
        raw = lock_path.read_text(encoding="ascii", errors="ignore").strip()
    except OSError:
        return None
    if not raw.isdigit():
        return None
    return int(raw)


def _remove_own_lock(lock_path: Path, owner_pid: int) -> None:
    current = _read_lock_owner(lock_path)
    if current is not None and current != owner_pid:
        return
    try:
        lock_path.unlink(missing_ok=True)
    except OSError:
        pass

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
        "description": "Read one UTF-8 note below the configured Obsidian vault; returns path, content, and sha256.",
        "required": ["path"],
        "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 1024}},
    },
    "librarian_note_update": {
        **_COMMON,
        "description": "Replace one UTF-8 note; optional expected_sha256 rejects stale writes.",
        "required": ["path", "content"],
        "properties": {
            "path": {"type": "string", "minLength": 1, "maxLength": 1024},
            "content": {"type": "string", "maxLength": 4_000_000},
            "expected_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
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
        "description": "Git-sync the Obsidian vault with its configured remote (ff-only pull; add/commit/push).",
        "properties": {
            "direction": {"type": "string", "enum": ["pull", "push", "both"], "default": "both"},
            "message": {"type": "string", "maxLength": _MAX_MESSAGE_LEN},
        },
    },
}


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    return subprocess.run(
        argv,
        check=False,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
        env=env,
    )


def _vault() -> Path:
    configured = os.getenv("OBSIDIAN_VAULT", "").strip()
    if not configured:
        raise ValueError("OBSIDIAN_VAULT is required")
    vault = Path(configured)
    if "\x00" in configured:
        raise ValueError("vault path contains a NUL byte")
    if not vault.exists() or not vault.is_dir():
        raise ValueError("configured Obsidian vault is unavailable")
    return vault.resolve()


def _is_forbidden_relative(posix: PurePosixPath) -> bool:
    parts = posix.parts
    if not parts:
        return False
    if parts[0] in {".git", _LOCK_NAME}:
        return True
    if any(part == ".git" for part in parts):
        return True
    return False


def _safe_path(raw: Any, *, must_exist: bool = False) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("note path is required")
    value = raw.strip()
    if "\x00" in value:
        raise ValueError("note path contains a NUL byte")
    windows = PureWindowsPath(value)
    posix = PurePosixPath(value.replace("\\", "/"))
    if windows.is_absolute() or windows.drive or posix.is_absolute():
        raise ValueError("note path must be relative to OBSIDIAN_VAULT")
    if any(part == ".." for part in posix.parts):
        raise ValueError("note path escapes OBSIDIAN_VAULT")
    if _is_forbidden_relative(posix):
        raise ValueError("note path targets a protected vault path")

    vault = _vault()
    candidate = (vault / Path(value)).resolve(strict=False)
    try:
        candidate.relative_to(vault)
    except ValueError as exc:
        raise ValueError("note path escapes OBSIDIAN_VAULT") from exc
    if must_exist and (not candidate.exists() or not candidate.is_file()):
        raise ValueError("note does not exist")
    return candidate


def _sha256_text(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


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


def _lock_dir(vault: Path) -> Path:
    """The vault's real Git dir (also for linked worktrees), else the vault."""
    dot_git = vault / ".git"
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():
        try:
            first = dot_git.read_text(encoding="utf-8").splitlines()[0]
        except (OSError, IndexError):
            first = ""
        if first.startswith("gitdir:"):
            target = Path(first[len("gitdir:") :].strip())
            if not target.is_absolute():
                target = vault / target
            if target.is_dir():
                return target
    return vault


@contextmanager
def _vault_lock(vault: Path) -> Iterator[None]:
    # Inside the Git dir the lock is invisible to `git status`/`git add`, so a
    # sync never commits or pushes it.
    lock_path = _lock_dir(vault) / _LOCK_NAME
    owner_pid = os.getpid()
    deadline = time.time() + _LOCK_STALE_SECONDS
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(owner_pid).encode("ascii", errors="ignore"))
            finally:
                os.close(fd)
            break
        except FileExistsError:
            if time.time() >= deadline:
                raise TimeoutError("vault lock timed out")
            owner = _read_lock_owner(lock_path)
            # Never steal a live owner's lock. Only reclaim a dead/unreadable token.
            if owner is None or not _pid_alive(owner):
                _remove_own_lock(lock_path, owner if owner is not None else -1)
                # If still present after reclaim attempt and deadline not hit, wait.
                if lock_path.exists() and (owner is None or _pid_alive(owner)):
                    time.sleep(0.05)
                continue
            time.sleep(0.05)
    try:
        yield
    finally:
        _remove_own_lock(lock_path, owner_pid)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return _run(["git", "-C", str(root), *args])


def _sanitize_message(raw: Any) -> str:
    if raw is None:
        return "librarian sync"
    if not isinstance(raw, str):
        raise ValueError("message must be a string")
    text = raw.strip()
    if not text:
        return "librarian sync"
    if len(text) > _MAX_MESSAGE_LEN:
        text = text[:_MAX_MESSAGE_LEN]
    return text


def _list_conflicts(root: Path) -> list[str]:
    status = _git(root, "status", "--porcelain")
    conflicts: list[str] = []
    for line in (status.stdout or "").splitlines():
        if len(line) < 4:
            continue
        code = line[:2]
        path = line[3:]
        if path.startswith('"') and path.endswith('"'):
            path = path[1:-1]
        if code in _UNMERGED_CODES or "U" in code:
            conflicts.append(path.replace("\\", "/"))
    return conflicts


def _ensure_paths_inside_vault(root: Path) -> None:
    status = _git(root, "status", "--porcelain")
    for line in (status.stdout or "").splitlines():
        if len(line) < 4:
            continue
        rel = line[3:]
        if rel.startswith('"') and rel.endswith('"'):
            rel = rel[1:-1]
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1]
        candidate = (root / rel).resolve(strict=False)
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"path escapes vault before commit: {rel}") from exc
        if candidate.is_symlink():
            target = candidate.resolve(strict=False)
            try:
                target.relative_to(root)
            except ValueError as exc:
                raise ValueError(f"symlink escapes vault before commit: {rel}") from exc


def _is_git_repo(root: Path) -> bool:
    inside = _git(root, "rev-parse", "--is-inside-work-tree")
    if inside.returncode != 0 or (inside.stdout or "").strip().lower() != "true":
        return False
    toplevel = _git(root, "rev-parse", "--show-toplevel")
    if toplevel.returncode != 0:
        return False
    try:
        resolved_root = root.resolve(strict=False)
        resolved_top = Path((toplevel.stdout or "").strip()).resolve(strict=False)
    except OSError:
        return False
    return os.path.normcase(str(resolved_root)) == os.path.normcase(str(resolved_top))


def _git_output(text: str | None) -> str:
    return redact_text((text or "").strip())


def _pull(root: Path) -> dict[str, Any] | None:
    result = _git(root, "pull", "--ff-only")
    if result.returncode == 0:
        conflicts = _list_conflicts(root)
        if conflicts:
            return {"ok": False, "error": "sync_conflict", "conflicts": conflicts}
        return None
    conflicts = _list_conflicts(root)
    stderr = result.stderr or ""
    if conflicts or "Not possible to fast-forward" in stderr or "divergent" in stderr.lower() or "fetch first" in stderr.lower() or "rejected" in stderr.lower():
        if not conflicts:
            conflicts = ["(divergent history; fast-forward only)"]
        return {"ok": False, "error": "sync_conflict", "conflicts": conflicts}
    return {
        "ok": False,
        "error": "pull_failed",
        "stderr": _git_output(stderr),
        "stdout": _git_output(result.stdout),
    }


def _push(root: Path, message: str) -> dict[str, Any] | None:
    conflicts = _list_conflicts(root)
    if conflicts:
        return {"ok": False, "error": "sync_conflict", "conflicts": conflicts}
    _ensure_paths_inside_vault(root)
    add = _git(root, "add", "-A", "--", ".")
    if add.returncode != 0:
        return {"ok": False, "error": "add_failed", "stderr": _git_output(add.stderr)}
    status = _git(root, "status", "--porcelain")
    if (status.stdout or "").strip():
        commit = _git(root, "commit", "-m", message)
        if commit.returncode != 0:
            err = (commit.stderr or commit.stdout or "").strip()
            if "nothing to commit" not in err.lower():
                return {"ok": False, "error": "commit_failed", "stderr": _git_output(err)}
    push = _git(root, "push")
    if push.returncode != 0:
        conflicts = _list_conflicts(root)
        if conflicts:
            return {"ok": False, "error": "sync_conflict", "conflicts": conflicts}
        return {"ok": False, "error": "push_failed", "stderr": _git_output(push.stderr)}
    return None


def _note_create(args: dict[str, Any], **_: Any) -> str:
    vault = _vault()
    with _vault_lock(vault):
        path = _safe_path(args.get("path"))
        if path.exists():
            return tool_error("note already exists", status="denied", success=False)
        content = args.get("content")
        if not isinstance(content, str):
            return tool_error("content must be a string", status="denied", success=False)
        _atomic_write(path, content)
        return tool_result({"success": True, "status": "completed", "path": path.relative_to(vault).as_posix()})


def _note_read(args: dict[str, Any], **_: Any) -> str:
    path = _safe_path(args.get("path"), must_exist=True)
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("note is not valid UTF-8") from exc
    return tool_result(
        {
            "success": True,
            "status": "completed",
            "path": path.relative_to(_vault()).as_posix(),
            "content": content,
            "sha256": _sha256_text(content),
        }
    )


def _note_update(args: dict[str, Any], **_: Any) -> str:
    vault = _vault()
    with _vault_lock(vault):
        path = _safe_path(args.get("path"), must_exist=True)
        content = args.get("content")
        if not isinstance(content, str):
            return tool_error("content must be a string", status="denied", success=False)
        current = path.read_text(encoding="utf-8")
        current_hash = _sha256_text(current)
        expected = args.get("expected_sha256")
        if expected is not None:
            if not isinstance(expected, str) or expected != current_hash:
                return tool_result(
                    {
                        "ok": False,
                        "success": False,
                        "error": "conflict",
                        "current_sha256": current_hash,
                    }
                )
        _atomic_write(path, content)
        return tool_result({"success": True, "status": "completed", "path": path.relative_to(vault).as_posix()})


def _note_delete(args: dict[str, Any], **_: Any) -> str:
    vault = _vault()
    with _vault_lock(vault):
        path = _safe_path(args.get("path"), must_exist=True)
        path.unlink()
        return tool_result({"success": True, "status": "completed", "path": path.relative_to(vault).as_posix()})


def _sync(args: dict[str, Any], **_: Any) -> str:
    direction = args.get("direction", "both")
    if direction not in {"pull", "push", "both"}:
        return tool_error("sync direction is not allowed", status="denied", success=False)
    try:
        message = _sanitize_message(args.get("message"))
    except ValueError as exc:
        return tool_error(str(exc), status="denied", success=False)

    vault = _vault()
    with _vault_lock(vault):
        if not _is_git_repo(vault):
            return tool_result({"ok": False, "success": False, "error": "vault_not_git_repo"})

        if direction in {"pull", "both"}:
            failed = _pull(vault)
            if failed is not None:
                return tool_result(failed)

        if direction in {"push", "both"}:
            failed = _push(vault, message)
            if failed is not None:
                return tool_result(failed)

        return tool_result({"ok": True, "success": True, "status": "completed", "direction": direction})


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
    except (OSError, ValueError, TypeError, TimeoutError) as exc:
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
