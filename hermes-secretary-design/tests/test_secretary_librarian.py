from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
_HAVE_GIT = shutil.which("git") is not None


def _load(monkeypatch, vault: Path):
    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **extra: json.dumps(data if data is not None else extra)
    registry.tool_error = lambda message, **extra: json.dumps({"error": str(message), **extra})
    tools = types.ModuleType("tools")
    tools.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)
    monkeypatch.setenv("OBSIDIAN_VAULT", str(vault))
    spec = importlib.util.spec_from_file_location(
        "secretary_librarian_test_plugin",
        ROOT / "plugins" / "secretary_librarian" / "__init__.py",
    )
    assert spec and spec.loader
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    return plugin


class Context:
    def __init__(self) -> None:
        self.entries = {}

    def register_tool(self, **kwargs) -> None:
        self.entries[kwargs["name"]] = kwargs


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        env={**dict(**{k: v for k, v in __import__("os").environ.items()}), "GIT_TERMINAL_PROMPT": "0"},
    )


def _init_identity(repo: Path) -> None:
    _git(repo, "config", "user.email", "librarian@example.com")
    _git(repo, "config", "user.name", "Librarian Test")


def test_librarian_note_crud_is_vault_scoped(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)
    context = Context()
    plugin.register(context)
    assert {"librarian_note_create", "librarian_note_read", "librarian_note_update", "librarian_note_delete"} <= set(context.entries)

    created = json.loads(context.entries["librarian_note_create"]["handler"]({"path": "notes/today.md", "content": "hello"}))
    assert created["success"] is True
    read = json.loads(context.entries["librarian_note_read"]["handler"]({"path": "notes/today.md"}))
    assert read["content"] == "hello"
    updated = json.loads(context.entries["librarian_note_update"]["handler"]({"path": "notes/today.md", "content": "updated"}))
    assert updated["success"] is True
    deleted = json.loads(context.entries["librarian_note_delete"]["handler"]({"path": "notes/today.md"}))
    assert deleted["success"] is True


def test_librarian_rejects_path_escape_and_git_metadata(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)
    context = Context()
    plugin.register(context)
    escaped = json.loads(context.entries["librarian_note_create"]["handler"]({"path": "../outside.md", "content": "x"}))
    assert escaped["status"] == "denied"
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("secret", encoding="utf-8")
    for name, args in (("librarian_note_read", {"path": ".git/config"}), ("librarian_note_create", {"path": ".git/new", "content": "x"})):
        result = json.loads(context.entries[name]["handler"](args))
        assert result["status"] == "denied"
    assert not (tmp_path.parent / "outside.md").exists()


def test_librarian_sync_non_git_vault_returns_structured_error(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)
    result = json.loads(plugin._sync({}))
    assert result["error"] == "vault_not_git_repo"


def test_librarian_update_requires_matching_hash_when_provided(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)
    context = Context()
    plugin.register(context)
    context.entries["librarian_note_create"]["handler"]({"path": "note.md", "content": "original"})
    read = json.loads(context.entries["librarian_note_read"]["handler"]({"path": "note.md"}))
    assert read["sha256"]
    stale = json.loads(context.entries["librarian_note_update"]["handler"]({"path": "note.md", "content": "stale", "expected_sha256": "wrong"}))
    assert stale["error"] == "conflict"
    assert (tmp_path / "note.md").read_text(encoding="utf-8") == "original"
    updated = json.loads(context.entries["librarian_note_update"]["handler"]({"path": "note.md", "content": "current", "expected_sha256": read["sha256"]}))
    assert updated["success"] is True


def test_librarian_sync_passes_message_as_single_git_argument(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)
    calls: list[list[str]] = []

    class Result:
        def __init__(self, stdout: str = "", returncode: int = 0) -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = ""

    def runner(argv: list[str]):
        calls.append(list(argv))
        if argv[-2:] == ["rev-parse", "--is-inside-work-tree"]:
            return Result("true\n")
        if "status" in argv and "--porcelain" in argv:
            # After add, report a staged change so commit runs with the message argv.
            if any("add" in call for call in calls):
                return Result("A  note.md\n")
            return Result("?? note.md\n")
        return Result("")

    plugin._run = runner
    (tmp_path / "note.md").write_text("x", encoding="utf-8")
    result = json.loads(plugin._sync({"direction": "push", "message": "hello;\necho nope"}))
    assert result.get("success") is True or result.get("ok") is True
    commit_calls = [argv for argv in calls if "commit" in argv]
    assert commit_calls
    assert any(argv[-1] == "hello;\necho nope" for argv in commit_calls)
    assert all(isinstance(argv, list) for argv in calls)


@pytest.mark.skipif(not _HAVE_GIT, reason="git not on PATH")
def test_librarian_sync_push_then_pull_fast_forwards(monkeypatch, tmp_path: Path) -> None:
    bare = tmp_path / "remote.git"
    vault = tmp_path / "vault"
    other = tmp_path / "other"
    bare.mkdir()
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(bare), str(vault)], check=True, capture_output=True)
    _init_identity(vault)
    (vault / "seed.md").write_text("seed", encoding="utf-8")
    _git(vault, "add", ".")
    _git(vault, "commit", "-m", "seed")
    _git(vault, "push", "-u", "origin", "HEAD")

    plugin = _load(monkeypatch, vault)
    context = Context()
    plugin.register(context)
    created = json.loads(context.entries["librarian_note_create"]["handler"]({"path": "notes/a.md", "content": "from-vault"}))
    assert created["success"] is True
    pushed = json.loads(context.entries["librarian_sync"]["handler"]({"direction": "push", "message": "add note"}))
    assert pushed.get("success") is True or pushed.get("ok") is True

    log = subprocess.run(["git", "--git-dir", str(bare), "log", "--oneline"], check=True, capture_output=True, text=True)
    assert "add note" in log.stdout

    subprocess.run(["git", "clone", str(bare), str(other)], check=True, capture_output=True)
    _init_identity(other)
    (other / "notes" / "a.md").write_text("from-other", encoding="utf-8")
    _git(other, "add", ".")
    _git(other, "commit", "-m", "other edit")
    _git(other, "push")

    pulled = json.loads(context.entries["librarian_sync"]["handler"]({"direction": "pull"}))
    assert pulled.get("success") is True or pulled.get("ok") is True
    read = json.loads(context.entries["librarian_note_read"]["handler"]({"path": "notes/a.md"}))
    assert read["content"] == "from-other"


@pytest.mark.skipif(not _HAVE_GIT, reason="git not on PATH")
def test_librarian_sync_divergent_histories_returns_conflict(monkeypatch, tmp_path: Path) -> None:
    bare = tmp_path / "remote.git"
    vault = tmp_path / "vault"
    other = tmp_path / "other"
    bare.mkdir()
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(bare), str(vault)], check=True, capture_output=True)
    _init_identity(vault)
    (vault / "shared.md").write_text("base", encoding="utf-8")
    _git(vault, "add", ".")
    _git(vault, "commit", "-m", "base")
    _git(vault, "push", "-u", "origin", "HEAD")
    subprocess.run(["git", "clone", str(bare), str(other)], check=True, capture_output=True)
    _init_identity(other)
    (other / "shared.md").write_text("other-side", encoding="utf-8")
    _git(other, "add", ".")
    _git(other, "commit", "-m", "other")
    _git(other, "push")
    remote_head_before_sync = subprocess.run(
        ["git", "--git-dir", str(bare), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    (vault / "shared.md").write_text("vault-side", encoding="utf-8")
    _git(vault, "add", ".")
    _git(vault, "commit", "-m", "vault")
    vault_head_before = _git(vault, "rev-parse", "HEAD").stdout.strip()

    plugin = _load(monkeypatch, vault)
    context = Context()
    plugin.register(context)
    sync = json.loads(context.entries["librarian_sync"]["handler"]({"direction": "both"}))
    assert sync.get("ok") is False or sync.get("success") is False
    assert sync["error"] == "sync_conflict"
    assert "conflicts" in sync

    remote_head_after = subprocess.run(
        ["git", "--git-dir", str(bare), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert remote_head_after == remote_head_before_sync
    vault_head_after = _git(vault, "rev-parse", "HEAD").stdout.strip()
    assert vault_head_after == vault_head_before
    # ensure no merge commit was created in vault
    parents = _git(vault, "rev-list", "--parents", "-n", "1", "HEAD").stdout.strip().split()
    assert len(parents) == 2  # sha + one parent => not a merge
