import subprocess
from pathlib import Path

import pytest
import yaml

import runtime.preflight as preflight

ROOT = Path(__file__).parents[1]


def test_runtime_dependency_set_is_exactly_pinned() -> None:
    """Break caught: a mutable upstream version enters the direct runtime."""
    lock = yaml.safe_load(
        (ROOT / "versions.lock.yml").read_text(encoding="utf-8")
    )

    assert lock["hermes"] == {
        "version": "0.22.4",
        "release": "2026.9.24",
        "commit": "4d04303818b61bf3aa09278af48356315515965b",
        "source": "https://github.com/NousResearch/hermes-agent",
        "update_gate": "canary_contract_suite",
    }
    assert lock["cursor_direct_provider"] == {
        "version": "2.0.0",
        "omp_commit": "667111575ebba136dadfd6989379e7f67e0d40d9",
        "agent_proto_blob": "766ee0c9419776c0c2f4d3d1cca53cc198a69840",
        "artifact_path": "cursor/provider-plugin/cursor",
        "update_gate": "canary_contract_suite",
    }
    assert lock["opencodex"]["version"] == "2.9.1"
    assert lock["opencodex"]["package"] == "@bitkyc08/opencodex"
    assert lock["opencodex"]["binary"] == "ocx"
    assert "cursor_api_proxy" not in lock
    assert "cursor_agent_cli" not in lock
    assert "cursor_adapter" not in lock


def test_preflight_accepts_pinned_hermes_binary_and_source_commit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    binary = tmp_path / "hermes"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(
        preflight.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0],
            0,
            stdout="Hermes Agent v0.22.4 (2026.9.24)\n",
            stderr="",
        ),
    )

    assert (
        preflight.validate_hermes_version(
            {
                "HERMES_BIN": str(binary),
                "HERMES_SOURCE_COMMIT": "4d04303818b61bf3aa09278af48356315515965b",
            }
        )
        is None
    )


def test_preflight_rejects_hermes_binary_version_mismatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    binary = tmp_path / "hermes"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(
        preflight.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0],
            0,
            stdout="Hermes Agent v0.21.3 (2026.9.24)\n",
            stderr="",
        ),
    )

    with pytest.raises(preflight.PreflightError, match="version mismatch"):
        preflight.validate_hermes_version(
            {
                "HERMES_BIN": str(binary),
                "HERMES_SOURCE_COMMIT": "4d04303818b61bf3aa09278af48356315515965b",
            }
        )


def test_preflight_rejects_hermes_source_commit_mismatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    binary = tmp_path / "hermes"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(
        preflight.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0],
            0,
            stdout="Hermes Agent v0.22.4 (2026.9.24)\n",
            stderr="",
        ),
    )

    with pytest.raises(preflight.PreflightError, match="commit mismatch"):
        preflight.validate_hermes_version(
            {
                "HERMES_BIN": str(binary),
                "HERMES_SOURCE_COMMIT": "deadbeef",
            }
        )


def test_preflight_required_cli_subcommands_pass(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    binary = tmp_path / "hermes"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(
        preflight.subprocess,
        "run",
        lambda args, **kwargs: subprocess.CompletedProcess(args, 0, stdout="", stderr=""),
    )

    assert preflight.validate_hermes_capabilities({"HERMES_BIN": str(binary)}) is None


def test_preflight_missing_cli_subcommand_fails_and_names_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    binary = tmp_path / "hermes"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")

    def fake_run(args, **kwargs):
        code = 2 if args[-3:] == ["computer-use", "screen", "--help"] else 0
        return subprocess.CompletedProcess(args, code, stdout="", stderr="")

    monkeypatch.setattr(preflight.subprocess, "run", fake_run)

    with pytest.raises(preflight.PreflightError, match="computer-use screen"):
        preflight.validate_hermes_capabilities({"HERMES_BIN": str(binary)})


def test_preflight_missing_binary_capability_check_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        preflight.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(FileNotFoundError("hermes")),
    )

    with pytest.raises(preflight.PreflightError, match="capabilit"):
        preflight.validate_hermes_capabilities({"HERMES_BIN": "/missing/hermes"})

    assert preflight.validate_hermes_capabilities(
        {"HERMES_BIN": "/missing/hermes", "HERMES_PREFLIGHT_ALLOW_MISSING": "1"}
    ) is None


def test_preflight_allows_missing_binary_only_with_explicit_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = {
        "HERMES_BIN": "/missing/hermes",
        "HERMES_PREFLIGHT_ALLOW_MISSING": "1",
    }

    assert preflight.validate_hermes_version(env) is None


def test_preflight_reads_hermes_commit_from_source_checkout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    binary = tmp_path / "hermes"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    source = tmp_path / "hermes-source"
    source.mkdir()
    expected_commit = "4d04303818b61bf3aa09278af48356315515965b"

    def fake_run(args, **kwargs):
        if args[0] == "git":
            return subprocess.CompletedProcess(args, 0, stdout=expected_commit + "\n", stderr="")
        return subprocess.CompletedProcess(
            args,
            0,
            stdout="Hermes Agent v0.22.4 (2026.9.24)\n",
            stderr="",
        )

    monkeypatch.setattr(preflight.subprocess, "run", fake_run)

    assert preflight.validate_hermes_version(
        {
            "HERMES_BIN": str(binary),
            "HERMES_SRC": str(source),
        }
    ) is None
