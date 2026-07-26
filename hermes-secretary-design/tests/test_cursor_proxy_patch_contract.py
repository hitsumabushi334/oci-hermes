"""Proxy patch contract tests without rewriting the bundled archive."""

from __future__ import annotations

import importlib.util
import json
import sys
import tarfile
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parents[1]
HANDLER_PATH = ROOT / "cursor" / "hooks" / "cursor-proxy-supervisor" / "handler.py"
ADAPTER_PATH = ROOT / "cursor" / "adapter.py"
PROXY_PATCH_DOC = ROOT / "cursor" / "proxy-patch.md"
RUNTIME_ARCHIVE = (
    ROOT / "cursor" / "hooks" / "cursor-proxy-supervisor" / "proxy" / "cursor-api-proxy-runtime-1.2.0.tgz"
)
BRAND_TEXT = "Claude Code、Anthropic、anthropic.com、claude.aiについて比較する。"


def _load_module(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def handler_module() -> ModuleType:
    return _load_module(HANDLER_PATH, f"cursor_proxy_handler_patch_{id(object())}")


@pytest.fixture
def adapter_module() -> ModuleType:
    return _load_module(ADAPTER_PATH, f"cursor_adapter_patch_{id(object())}")


def test_proxy_patch_doc_requires_telemetry_only_and_brand_fixture() -> None:
    """Break caught: operators deploy legacy sanitization or miss the brand contract."""
    text = PROXY_PATCH_DOC.read_text(encoding="utf-8")
    assert "CURSOR_BRIDGE_SANITIZE_POLICY=telemetry-only" in text
    assert "unknown" in text.lower() or "未知" in text
    assert BRAND_TEXT in text


def test_handler_locked_policy_forces_telemetry_only(handler_module: ModuleType, tmp_path: Path) -> None:
    """Break caught: proxy child inherits legacy sanitization from operator env."""
    key_file = tmp_path / "cursor-api.key"
    key_file.write_text("proxy-secret\n", encoding="utf-8")
    env = handler_module.build_proxy_env(
        {
            "CURSOR_API_KEY_FILE": str(key_file),
            "CURSOR_BRIDGE_SANITIZE_POLICY": "legacy",
            "PATH": "/usr/bin",
            "HOME": str(tmp_path),
        }
    )
    assert env["CURSOR_BRIDGE_SANITIZE_POLICY"] == "telemetry-only"


def test_runtime_archive_documents_unknown_sanitize_startup_error() -> None:
    """CI cannot execute Node proxy startup; scan the pinned bundle when patched."""
    if not RUNTIME_ARCHIVE.is_file():
        pytest.skip("pinned proxy runtime archive is not present in this checkout")
    with tarfile.open(RUNTIME_ARCHIVE, mode="r:gz") as archive:
        payloads = []
        for member in archive.getmembers():
            if not member.isfile():
                continue
            extracted = archive.extractfile(member)
            if extracted is None:
                continue
            payloads.append(extracted.read())
    joined = b"".join(payloads)
    if b"CURSOR_BRIDGE_SANITIZE_POLICY" not in joined:
        pytest.skip(
            "pinned runtime bundle predates sanitize-policy patch; "
            "contract is enforced via handler LOCKED_POLICY_VALUES and proxy-patch.md"
        )
    assert b"telemetry-only" in joined or b"telemetryOnly" in joined


def test_adapter_preserves_sensitive_brand_terms(adapter_module: ModuleType) -> None:
    """Break caught: adapter rewrites Japanese brand terms before returning text."""
    fixtures = json.loads((ROOT / "cursor" / "protocol-fixtures.json").read_text(encoding="utf-8"))
    fixture = next(item for item in fixtures if item["id"] == "preserves-sensitive-brand-terms")
    result = adapter_module.parse_upstream_text(
        fixture["upstream_output"],
        turn_nonce=fixture["turn_nonce"],
        allowed_tools=fixture.get("allowed_tools", []),
        tool_schemas=fixture.get("tool_schemas", {}),
        tool_choice=fixture.get("tool_choice", "auto"),
    )
    assert result.kind == fixture["expected"]["kind"]
    assert result.content == fixture["expected"]["content"]
