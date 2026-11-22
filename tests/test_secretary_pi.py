from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    result = subprocess.run(
        ["git", "init", str(repo)],
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return repo


def _set_repo_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    repo = _git_repo(tmp_path)
    monkeypatch.setenv("PI_ALLOWED_ROOT", str(tmp_path.resolve()))
    monkeypatch.setenv("PI_REPO_ROOT", str(repo))
    return repo


def _load(monkeypatch: pytest.MonkeyPatch):
    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **extra: json.dumps(data if data is not None else extra)
    registry.tool_error = lambda message, **extra: json.dumps({"error": str(message), **extra})
    tools = types.ModuleType("tools")
    tools.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)
    spec = importlib.util.spec_from_file_location(
        "secretary_pi_test_plugin", ROOT / "plugins" / "secretary_pi" / "__init__.py"
    )
    assert spec and spec.loader
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    plugin.set_caller_resolver(lambda _kwargs: "pi")
    return plugin


class Context:
    def __init__(self) -> None:
        self.entries: dict[str, dict[str, object]] = {}

    def register_tool(self, **kwargs: object) -> None:
        self.entries[str(kwargs["name"])] = kwargs


def test_pi_registers_bounded_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    plugin = _load(monkeypatch)
    context = Context()

    plugin.register(context)

    assert set(context.entries) == {"pi_worktree_create", "pi_status"}
    assert all(
        entry["schema"]["additionalProperties"] is False  # type: ignore[index]
        for entry in context.entries.values()
    )


def test_pi_denies_non_pi_caller(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch)
    plugin.set_caller_resolver(lambda _kwargs: "general")
    context = Context()
    plugin.register(context)

    result = json.loads(
        context.entries["pi_status"]["handler"](  # type: ignore[operator]
            {"worktree": str(tmp_path)}, session_id="session", task_id="task"
        )
    )

    assert result["status"] == "denied"
    assert result["success"] is False


def test_pi_denies_path_escape(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch)
    root = tmp_path / "worktrees"
    root.mkdir()
    monkeypatch.setenv("PI_WORKTREE_ROOT", str(root))
    context = Context()
    plugin.register(context)
    outside = tmp_path / "outside"
    outside.mkdir()

    result = json.loads(
        context.entries["pi_status"]["handler"](  # type: ignore[operator]
            {"worktree": str(outside)}, session_id="session", task_id="task"
        )
    )

    assert result["status"] == "denied"
    assert result["success"] is False
    assert "escapes" in result["error"]

def test_pi_denies_symlink_escape(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch)
    root = tmp_path / "worktrees"
    root.mkdir()
    monkeypatch.setenv("PI_WORKTREE_ROOT", str(root))
    outside = tmp_path / "outside"
    outside.mkdir()
    link = root / "request-link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    context = Context()
    plugin.register(context)

    result = json.loads(
        context.entries["pi_status"]["handler"](  # type: ignore[operator]
            {"worktree": str(link)}, session_id="session", task_id="task"
        )
    )

    assert result["status"] == "denied"
    assert result["success"] is False
    assert "escapes" in result["error"]


def test_pi_requires_explicit_repo_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _load(monkeypatch)
    monkeypatch.delenv("PI_REPO_ROOT", raising=False)
    monkeypatch.delenv("PI_ALLOWED_ROOT", raising=False)
    # Simulated production copy: parents[3] would be /var/lib, never a checkout.
    monkeypatch.setattr(
        plugin,
        "__file__",
        str(tmp_path / "var" / "lib" / "hermes" / "plugins" / "secretary_pi" / "__init__.py"),
    )

    with pytest.raises(ValueError, match="PI_REPO_ROOT"):
        plugin._repo_root()


def test_pi_rejects_repo_outside_allowed_prefix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _load(monkeypatch)
    repo = _git_repo(tmp_path)
    monkeypatch.delenv("PI_ALLOWED_ROOT", raising=False)
    monkeypatch.setenv("PI_REPO_ROOT", str(repo))

    with pytest.raises(ValueError, match="allowed workspace"):
        plugin._repo_root()


def test_pi_rejects_non_git_repo_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch)
    root = tmp_path / "worktrees"
    root.mkdir()
    repo = tmp_path / "not-a-repo"
    repo.mkdir()
    monkeypatch.setenv("PI_ALLOWED_ROOT", str(tmp_path.resolve()))
    monkeypatch.setenv("PI_WORKTREE_ROOT", str(root))
    monkeypatch.setenv("PI_REPO_ROOT", str(repo))
    context = Context()
    plugin.register(context)

    result = json.loads(
        context.entries["pi_worktree_create"]["handler"](  # type: ignore[operator]
            {"request_id": "request-1"}, session_id="session", task_id="task"
        )
    )

    assert result["status"] == "denied"
    assert result["success"] is False
    assert "Git checkout" in result["error"]


def test_pi_rejects_sensitive_repo_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _load(monkeypatch)
    root = tmp_path / "worktrees"
    root.mkdir()
    sensitive = tmp_path / "state.db"
    sensitive.mkdir()
    monkeypatch.setenv("PI_ALLOWED_ROOT", str(tmp_path.resolve()))
    monkeypatch.setenv("PI_WORKTREE_ROOT", str(root))
    monkeypatch.setenv("PI_REPO_ROOT", str(sensitive))
    context = Context()
    plugin.register(context)

    result = json.loads(
        context.entries["pi_worktree_create"]["handler"](  # type: ignore[operator]
            {"request_id": "request-1"}, session_id="session", task_id="task"
        )
    )

    assert result["status"] == "denied"
    assert result["success"] is False
    assert "allowed workspace" in result["error"]


def test_pi_creates_worktree_under_configured_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _load(monkeypatch)
    _set_repo_root(monkeypatch, tmp_path)
    root = tmp_path / "worktrees"
    monkeypatch.setenv("PI_WORKTREE_ROOT", str(root))
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kwargs))
        if argv[:3] == ["git", "worktree", "add"]:
            Path(argv[4]).mkdir()
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
    monkeypatch.setattr(plugin.subprocess, "run", fake_run)
    context = Context()
    plugin.register(context)

    result = json.loads(
        context.entries["pi_worktree_create"]["handler"](  # type: ignore[operator]
            {"request_id": "request-1"}, session_id="session", task_id="task"
        )
    )

    worktree = Path(result["worktree"])
    assert result["status"] == "completed"
    assert calls[-1][0][:3] == ["git", "worktree", "add"]
    assert Path(calls[-1][0][4]) == worktree


def test_pi_sanitizes_environment_for_git(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _load(monkeypatch)
    root = tmp_path / "worktrees"
    worktree = root / "request-1"
    worktree.mkdir(parents=True)
    monkeypatch.setenv("PI_WORKTREE_ROOT", str(root))
    monkeypatch.setenv("DISCORD_TOKEN", "discord-secret")
    monkeypatch.setenv("HERMES_HOME", "/var/lib/hermes")
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(plugin.subprocess, "run", fake_run)
    context = Context()
    plugin.register(context)

    result = json.loads(
        context.entries["pi_status"]["handler"](  # type: ignore[operator]
            {"worktree": str(worktree)}, session_id="session", task_id="task"
        )
    )

    assert result["status"] == "completed"
    assert set(calls[0][1]["env"]) <= {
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
    assert "DISCORD_TOKEN" not in calls[0][1]["env"]
    assert "HERMES_HOME" not in calls[0][1]["env"]


def test_pi_status_returns_git_porcelain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _load(monkeypatch)
    root = tmp_path / "worktrees"
    worktree = root / "request-1"
    worktree.mkdir(parents=True)
    monkeypatch.setenv("PI_WORKTREE_ROOT", str(root))
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout=" M file.py\n", stderr="")

    monkeypatch.setattr(plugin.subprocess, "run", fake_run)
    context = Context()
    plugin.register(context)

    result = json.loads(
        context.entries["pi_status"]["handler"](  # type: ignore[operator]
            {"worktree": str(worktree)}, session_id="session", task_id="task"
        )
    )

    assert result["status"] == "completed"
    assert "M file.py" in result["porcelain"]
    assert calls[0][1]["cwd"] == worktree.resolve()
