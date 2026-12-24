"""Atomic edits of a Hermes profile ``.env``.

A multiplexed gateway resolves a routed profile's ``get_secret()`` from that
profile's ``.env`` only, never from the gateway ``EnvironmentFile``. Readers hit
the file on every turn, so writes go through a temp file plus ``os.replace``.
Writers live in separate processes (Discord secret commands in the gateway, the
config renderer in a Bot Admin subprocess), so each read-modify-replace runs under
an interprocess lock on ``<home>/.env.lock``.
"""

from __future__ import annotations

import os
import re
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# Re-entrant per thread so a caller can hold the lock across its own check and set_profile_env().
_held = threading.local()
_THREAD_LOCK = threading.RLock()


def _lock_file(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX)


def _unlock_file(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def profile_env_lock(home: Path) -> Iterator[None]:
    """Serialize every edit of ``<home>/.env`` across threads and processes."""
    held: set[str] = _held.__dict__.setdefault("homes", set())
    key = os.path.normcase(os.path.abspath(home))
    if key in held:
        yield
        return
    with _THREAD_LOCK:
        fd = os.open(Path(home) / ".env.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            _lock_file(fd)
            held.add(key)
            try:
                yield
            finally:
                held.discard(key)
                _unlock_file(fd)
        finally:
            os.close(fd)


def _line_name(line: str) -> str | None:
    stripped = line.strip().removeprefix("export ").lstrip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    return stripped.split("=", 1)[0].strip()


def read_profile_env_names(home: Path) -> set[str]:
    """Names defined in ``<home>/.env`` (never values)."""
    path = home / ".env"
    if not path.exists():
        return set()
    names = (_line_name(line) for line in path.read_text(encoding="utf-8-sig").splitlines())
    return {name for name in names if name}


def set_profile_env(home: Path, name: str, value: str | None, *, preserve_existing: bool = False) -> None:
    """Set (or drop, when ``value`` is falsy) ``name`` in ``<home>/.env``; keep every other line."""
    if value is not None and ("\n" in value or "\r" in value):
        raise ValueError(f"invalid newline in {name}")
    if value and os.getenv("OCI_ENCRYPTED_CREDENTIALS") == "1":
        raise PermissionError("profile credentials are managed by systemd")
    with profile_env_lock(home):
        _replace_profile_env(home, name, value, preserve_existing=preserve_existing)


def _replace_profile_env(
    home: Path, name: str, value: str | None, *, preserve_existing: bool
) -> None:
    path = home / ".env"
    # utf-8-sig: Hermes strips a BOM before parsing, so the first name must match without it.
    lines = path.read_text(encoding="utf-8-sig").splitlines(keepends=True) if path.exists() else []
    if preserve_existing:
        for line in reversed(lines):
            if _line_name(line) == name:
                existing = re.split(r"\s+#", line.split("=", 1)[1], maxsplit=1)[0].strip()
                if existing not in {"", "''", '""'}:
                    return
                break
    kept = [line for line in lines if _line_name(line) != name]
    if value:
        if kept and not kept[-1].endswith("\n"):
            kept[-1] += "\n"
        kept.append(f"{name}={value}\n")
    if kept == lines:
        return
    if path.is_symlink():
        raise PermissionError("cannot replace a linked profile environment")
    fd, tmp_name = tempfile.mkstemp(dir=home, prefix=".env.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("".join(kept))
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
