"""Atomic edits of a Hermes profile ``.env``.

A multiplexed gateway resolves a routed profile's ``get_secret()`` from that
profile's ``.env`` only, never from the gateway ``EnvironmentFile``. Readers hit
the file on every turn, so writes go through a temp file plus ``os.replace``.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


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


def set_profile_env(home: Path, name: str, value: str | None) -> None:
    """Set (or drop, when ``value`` is falsy) ``name`` in ``<home>/.env``; keep every other line."""
    if value is not None and ("\n" in value or "\r" in value):
        raise ValueError(f"invalid newline in {name}")
    path = home / ".env"
    # utf-8-sig: Hermes strips a BOM before parsing, so the first name must match without it.
    lines = path.read_text(encoding="utf-8-sig").splitlines(keepends=True) if path.exists() else []
    kept = [line for line in lines if _line_name(line) != name]
    if value:
        if kept and not kept[-1].endswith("\n"):
            kept[-1] += "\n"
        kept.append(f"{name}={value}\n")
    if kept == lines:
        return
    fd, tmp_name = tempfile.mkstemp(dir=home, prefix=".env.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("".join(kept))
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
