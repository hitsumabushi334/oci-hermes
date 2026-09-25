from __future__ import annotations

"""Hermes Pi tools for isolated repository worktrees.

The plugin deliberately exposes only fixed ``git`` subprocesses. Every
operation resolves the dispatch caller and accepts worktrees below the
configured Pi root. The Git checkout is ``PI_REPO_ROOT`` (must sit under
``/var/lib/hermes-secretary/pi`` unless ``PI_ALLOWED_ROOT`` is set for tests).
``__file__`` is never used as a repository path.
"""

import os
import re
import subprocess
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from tools.registry import tool_error, tool_result

from runtime.caller import CallerResolutionError, CallerResolver, resolve_caller_profile

_DEFAULT_ROOT = Path("/var/lib/hermes-secretary/pi/worktrees")
_ALLOWED_PREFIX = Path("/var/lib/hermes-secretary/pi")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_COMMON_SCHEMA = {"type": "object", "additionalProperties": False}
_MAX_OUTPUT = 16_384
_REPO_VALIDATION_TIMEOUT_SECONDS = 10

# Keep subprocesses useful for ordinary Git operations while never forwarding
# profile credentials, Hermes state paths, or import-path overrides.
_SAFE_ENV_KEYS = frozenset(
    {
        "HOME",
        "LANG",
        "LANGUAGE",
        "LC_ALL",
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "TMPDIR",
        "USERPROFILE",
        "VIRTUAL_ENV",
        "WINDIR",
    }
)

SCHEMAS: dict[str, dict[str, Any]] = {
    "pi_worktree_create": {
        **_COMMON_SCHEMA,
        "description": "Create a detached Git worktree below the Pi worktree root.",
        "required": ["request_id"],
        "properties": {
            "request_id": {
                "type": "string",
                "pattern": r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$",
                "minLength": 1,
                "maxLength": 64,
            }
        },
    },
    "pi_status": {
        **_COMMON_SCHEMA,
        "description": "Read porcelain Git status for one Pi worktree.",
        "required": ["worktree"],
        "properties": {
            "worktree": {"type": "string", "minLength": 1, "maxLength": 1024}
        },
    },
}

_RESOLVER: CallerResolver | None = None


def set_caller_resolver(resolver: CallerResolver | None) -> None:
    """Install a caller resolver for Hermes dispatch or isolated tests."""
    global _RESOLVER
    _RESOLVER = resolver


def _within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _sensitive_path(path: Path) -> bool:
    """Reject names that identify protected Hermes or production locations."""
    resolved = path.resolve(strict=False)
    parts = {part.casefold() for part in resolved.parts}
    if "state.db" in parts or "hermes-secrets" in parts:
        return True
    protected = [Path("/etc"), Path("/var/lib/hermes"), Path("/etc/hermes-secrets")]
    if os.name == "posix":
        protected.append(Path("/root"))
    elif Path.home().name.casefold() == "root":
        protected.append(Path.home())
    return any(_within(resolved, item.resolve(strict=False)) for item in protected)


def _root(*, create: bool = False) -> Path:
    raw = os.getenv("PI_WORKTREE_ROOT", "").strip()
    value = raw or str(_DEFAULT_ROOT)
    if "\x00" in value:
        raise ValueError("Pi worktree root contains a NUL byte")
    if any(part == ".." for part in PurePosixPath(value.replace("\\", "/")).parts):
        raise ValueError("Pi worktree root contains traversal")
    root = Path(value)
    if root.is_symlink():
        raise ValueError("Pi worktree root must not be a symlink")
    if _sensitive_path(root.resolve(strict=False)):
        raise ValueError("Pi worktree root is not an allowed workspace")
    if create:
        root.mkdir(parents=True, exist_ok=True)
    if not root.exists() or not root.is_dir():
        raise ValueError("configured Pi worktree root is unavailable")
    resolved = root.resolve()
    if _sensitive_path(resolved):
        raise ValueError("Pi worktree root is not an allowed workspace")
    return resolved


def _allowed_prefixes() -> list[Path]:
    prefixes = [_ALLOWED_PREFIX]
    extra = os.getenv("PI_ALLOWED_ROOT", "").strip()
    if extra:
        if "\x00" in extra or any(
            part == ".." for part in PurePosixPath(extra.replace("\\", "/")).parts
        ):
            raise ValueError("PI_ALLOWED_ROOT is invalid")
        extra_path = Path(extra).resolve(strict=False)
        if extra_path == extra_path.anchor or extra_path == Path("/"):
            raise ValueError("PI_ALLOWED_ROOT is too broad")
        if _sensitive_path(extra_path):
            raise ValueError("PI_ALLOWED_ROOT is not an allowed workspace")
        prefixes.append(extra_path)
    return [path.resolve(strict=False) for path in prefixes]


def _under_allowed_prefix(path: Path) -> bool:
    return any(_within(path, prefix) for prefix in _allowed_prefixes())


def _repo_root() -> Path:
    """Require an explicit PI_REPO_ROOT under an allowlisted prefix.

    Plugin install copies this file to HERMES_HOME/plugins/secretary_pi, so
    ``Path(__file__).parents[n]`` must never be treated as the Git checkout.
    """
    raw = os.getenv("PI_REPO_ROOT", "").strip()
    if not raw or "\x00" in raw:
        raise ValueError("PI_REPO_ROOT must name an existing Git checkout")
    if any(part == ".." for part in PurePosixPath(raw.replace("\\", "/")).parts):
        raise ValueError("PI_REPO_ROOT contains traversal")
    root = Path(raw)
    if not root.exists() or not root.is_dir():
        raise ValueError("PI_REPO_ROOT must name an existing Git checkout")
    resolved = root.resolve()
    if _sensitive_path(resolved) or not _under_allowed_prefix(resolved):
        raise ValueError("PI_REPO_ROOT is not an allowed workspace")
    result = subprocess.run(
        ["git", "rev-parse", "--git-dir"],
        cwd=resolved,
        capture_output=True,
        check=False,
        env=_safe_environment(),
        shell=False,
        text=True,
        timeout=_REPO_VALIDATION_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise ValueError("PI_REPO_ROOT must name an existing Git checkout")
    return resolved


def _safe_worktree(raw: Any) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("worktree is required")
    value = raw.strip()
    if "\x00" in value:
        raise ValueError("worktree contains a NUL byte")
    if len(value) > 1024:
        raise ValueError("worktree is too long")

    posix = PurePosixPath(value.replace("\\", "/"))
    windows = PureWindowsPath(value)
    is_absolute = posix.is_absolute() or windows.is_absolute() or bool(windows.drive)
    if not is_absolute and any(part == ".." for part in posix.parts):
        raise ValueError("worktree escapes the Pi worktree root")

    root = _root()
    candidate = Path(value) if is_absolute else root / value
    candidate = candidate.resolve(strict=False)
    try:
        relative = candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("worktree escapes the Pi worktree root") from exc
    if not relative.parts:
        raise ValueError("Pi worktree root itself is not a worktree")
    if _sensitive_path(candidate):
        raise ValueError("worktree is a protected path")
    if not candidate.exists() or not candidate.is_dir():
        raise ValueError("worktree does not exist")
    return candidate


def _safe_environment() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key in _SAFE_ENV_KEYS}


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else ""


def _clip(value: Any) -> str:
    text = _text(value)
    if len(text) <= _MAX_OUTPUT:
        return text
    return text[:_MAX_OUTPUT] + "\n[output truncated]"


def _create(args: dict[str, Any]) -> str:
    request_id = args.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        return tool_error("request_id is invalid", status="denied", success=False)

    repo_root = _repo_root()
    root = _root(create=True)
    worktree = (root / request_id).resolve(strict=False)
    try:
        worktree.relative_to(root)
    except ValueError as exc:
        raise ValueError("worktree escapes the Pi worktree root") from exc
    if worktree == root or worktree.exists() or worktree.is_symlink():
        return tool_error("worktree already exists", status="denied", success=False)

    result = subprocess.run(
        ["git", "worktree", "add", "--detach", str(worktree), "HEAD"],
        cwd=repo_root,
        capture_output=True,
        check=False,
        env=_safe_environment(),
        shell=False,
        text=True,
    )
    if result.returncode != 0:
        return tool_error("git worktree creation failed", status="denied", success=False)
    if not worktree.exists() or not worktree.is_dir():
        return tool_error("git did not create the requested worktree", status="denied", success=False)
    return tool_result(
        {
            "success": True,
            "status": "completed",
            "request_id": request_id,
            "worktree": str(worktree),
        }
    )


def _status(args: dict[str, Any]) -> str:
    worktree = _safe_worktree(args.get("worktree"))
    result = subprocess.run(
        ["git", "status", "--porcelain", "--"],
        cwd=worktree,
        capture_output=True,
        check=False,
        env=_safe_environment(),
        shell=False,
        text=True,
    )
    if result.returncode != 0:
        return tool_error("git status failed", status="denied", success=False)
    porcelain = _clip(result.stdout)
    return tool_result(
        {
            "success": True,
            "status": "completed",
            "worktree": str(worktree),
            "porcelain": porcelain,
            "clean": not bool(porcelain.strip()),
        }
    )


def _authorize(kwargs: dict[str, Any]) -> None:
    caller = resolve_caller_profile(kwargs, resolver=_RESOLVER)
    if caller != "pi":
        raise CallerResolutionError("Pi tools require the pi caller profile")


def _handle(name: str, args: dict[str, Any], **kwargs: Any) -> str:
    try:
        _authorize(kwargs)
        if name not in SCHEMAS:
            return tool_error("unknown Pi operation", status="denied", success=False)
        arguments = dict(args or {})
        if name == "pi_worktree_create":
            return _create(arguments)
        if name == "pi_status":
            return _status(arguments)
        return tool_error("unknown Pi operation", status="denied", success=False)
    except CallerResolutionError as exc:
        return tool_error(str(exc), status="denied", success=False)
    except subprocess.TimeoutExpired:
        return tool_error("git timed out", status="denied", success=False)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        return tool_error(str(exc), status="denied", success=False)
    except Exception as exc:  # noqa: BLE001 - plugin boundary must fail closed
        return tool_error(f"Pi tool failed: {type(exc).__name__}", status="denied", success=False)


def register(ctx) -> None:
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name,
            toolset="secretary_pi",
            schema=schema,
            handler=lambda args, _name=name, **kwargs: _handle(_name, args, **kwargs),
            emoji="p",
        )
