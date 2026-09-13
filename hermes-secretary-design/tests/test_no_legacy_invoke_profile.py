from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCAN_DIRECTORIES = (
    "plugins",
    "runtime",
    "config",
    "profiles",
    "schemas",
    "deployment",
    "policy",
)
SCAN_FILES = (
    "testing/profile-behavior-cases.yml",
    "scripts/validate_artifacts.py",
)
SKIP_DIRECTORY_NAMES = frozenset(
    {
        ".git",
        ".venv",
        ".pytest_cache",
        "__pycache__",
        "graphify-out",
        "node_modules",
    }
)
LEGACY_SYMBOLS = ("invoke_profile", "ProfileInvoker", "secretary_invoke")
# Split / reconstructed tokens that would hide a leftover invoke path from
# a naive substring scanner. These are never a valid current-path spelling.
EVASION_PATTERNS = (
    re.compile(rb'"secretary_"\s*\+\s*"invoke'),
    re.compile(rb"'secretary_'\s*\+\s*'invoke"),
    re.compile(rb'"invoke_"\s*\+\s*"profile'),
    re.compile(rb"'invoke_'\s*\+\s*'profile"),
    re.compile(rb'"secretary_"\s*\+\s*"'),
    re.compile(rb'"invoke_"\s*\+\s*"'),
)


def _paths_to_scan() -> list[Path]:
    paths: list[Path] = []
    for directory_name in SCAN_DIRECTORIES:
        directory = ROOT / directory_name
        if not directory.is_dir():
            continue
        paths.extend(
            path
            for path in directory.rglob("*")
            if path.is_file()
            and not any(
                part in SKIP_DIRECTORY_NAMES
                for part in path.relative_to(ROOT).parts
            )
        )
    paths.extend(ROOT / file_name for file_name in SCAN_FILES)
    return paths


def _is_allowed_legacy_mention(path: Path, line: bytes) -> bool:
    """Allow full tokens only as uninstall cleanup or explicit forbid lists."""
    relative = path.relative_to(ROOT).as_posix()
    stripped = line.strip()
    if relative == "deployment/oci/install.sh":
        return stripped.startswith(b"rm -rf") and b"secretary_invoke" in stripped
    if relative == "scripts/validate_artifacts.py":
        if stripped in {
            b'"invoke_profile",',
            b'"secretary_invoke",',
            b'"profile.invoke",',
        }:
            return True
        deny_markers = (
            b"legacy profile invocation field is forbidden",
            b"legacy bridge name is forbidden",
            b"must not copy secretary_invoke",
            b'if "secretary_invoke" in catalog_map',
            b'if "secretary_invoke" in stripped',
            b"obsolete profile invocation schema must be deleted",
            b"profile-invocation.schema.json",
            b"profile-result.schema.json",
        )
        return any(marker in line for marker in deny_markers)
    return False


def test_current_runtime_tree_has_no_legacy_profile_invocation_symbols() -> None:
    """Break caught: a v2 profile invocation path remains in current runtime assets."""
    hits: list[str] = []
    for path in _paths_to_scan():
        for line_number, line in enumerate(path.read_bytes().splitlines(), start=1):
            for pattern in EVASION_PATTERNS:
                if pattern.search(line):
                    hits.append(
                        f"{path.relative_to(ROOT)}:{line_number}: split-token evasion"
                    )
            for symbol in LEGACY_SYMBOLS:
                if symbol.encode("utf-8") not in line:
                    continue
                if _is_allowed_legacy_mention(path, line):
                    continue
                hits.append(f"{path.relative_to(ROOT)}:{line_number}: {symbol}")

    assert hits == []
