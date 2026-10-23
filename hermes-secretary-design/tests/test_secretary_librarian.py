from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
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


def test_librarian_rejects_symlinks_into_git_metadata(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)
    context = Context()
    plugin.register(context)
    (tmp_path / ".git").mkdir()
    config = tmp_path / ".git" / "config"
    config.write_text("secret", encoding="utf-8")
    (tmp_path / "notes").mkdir()
    try:
        os.symlink(config, tmp_path / "notes" / "link.md")
        os.symlink(tmp_path / ".git", tmp_path / "notes" / "gitdir", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available on this host")
    for path in ("notes/link.md", "notes/gitdir/config"):
        for name, args in (
            ("librarian_note_read", {"path": path}),
            ("librarian_note_update", {"path": path, "content": "pwned"}),
            ("librarian_note_delete", {"path": path}),
        ):
            result = json.loads(context.entries[name]["handler"](args))
            assert result["status"] == "denied", (name, path, result)
    assert config.read_text(encoding="utf-8") == "secret"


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
        if argv[-2:] == ["rev-parse", "--show-toplevel"]:
            return Result(str(tmp_path.resolve()) + "\n")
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
def test_librarian_sync_never_commits_the_vault_lock(monkeypatch, tmp_path: Path) -> None:
    bare = tmp_path / "remote.git"
    vault = tmp_path / "vault"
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
    context.entries["librarian_note_create"]["handler"]({"path": "notes/a.md", "content": "x"})
    pushed = json.loads(context.entries["librarian_sync"]["handler"]({"direction": "push", "message": "add note"}))
    assert pushed.get("success") is True or pushed.get("ok") is True

    tree = subprocess.run(
        ["git", "--git-dir", str(bare), "ls-tree", "-r", "--name-only", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    assert "notes/a.md" in tree
    assert plugin._LOCK_NAME not in tree


def test_vault_lock_lives_in_linked_worktree_git_dir(monkeypatch, tmp_path: Path) -> None:
    # A linked worktree's `.git` is a file pointing at its real git dir.
    git_dir = tmp_path / "main.git" / "worktrees" / "vault"
    git_dir.mkdir(parents=True)
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / ".git").write_text(f"gitdir: {git_dir}\n", encoding="utf-8")
    plugin = _load(monkeypatch, vault)
    with plugin._vault_lock(vault):
        assert (git_dir / plugin._LOCK_NAME).exists()
        assert not (vault / plugin._LOCK_NAME).exists()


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


def test_vault_lock_reclaims_crash_leftover_even_if_its_pid_is_reused(
    monkeypatch, tmp_path: Path
) -> None:
    """A lock left by a crashed gateway must not block forever once its PID is reused."""
    plugin = _load(monkeypatch, tmp_path)
    monkeypatch.setattr(plugin, "_LOCK_STALE_SECONDS", 0.5)
    # The recorded PID is alive (this process), but nobody holds the lock.
    (tmp_path / plugin._LOCK_NAME).write_text(str(os.getpid()), encoding="ascii")
    with plugin._vault_lock(tmp_path):
        pass


def test_vault_lock_waits_for_a_live_holder(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)
    monkeypatch.setattr(plugin, "_LOCK_STALE_SECONDS", 0.3)
    entered = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with plugin._vault_lock(tmp_path):
            entered.set()
            release.wait(timeout=5)

    thread = threading.Thread(target=holder)
    thread.start()
    assert entered.wait(timeout=2)
    with pytest.raises(TimeoutError):
        with plugin._vault_lock(tmp_path):
            pass
    release.set()
    thread.join(timeout=5)
    with plugin._vault_lock(tmp_path):
        pass


@pytest.mark.skipif(not _HAVE_GIT, reason="git not on PATH")
def test_is_git_repo_rejects_subdirectory_of_larger_worktree(monkeypatch, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    nested = repo / "vault"
    nested.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    plugin = _load(monkeypatch, nested)
    assert plugin._is_git_repo(nested.resolve()) is False
    assert plugin._is_git_repo(repo.resolve()) is True


def test_sync_redacts_credentials_from_git_stderr(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)

    class Result:
        def __init__(self, stdout: str = "", stderr: str = "", returncode: int = 0) -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def runner(argv: list[str]):
        if argv[-2:] == ["rev-parse", "--is-inside-work-tree"]:
            return Result("true\n")
        if argv[-2:] == ["rev-parse", "--show-toplevel"]:
            return Result(str(tmp_path.resolve()) + "\n")
        if "pull" in argv:
            return Result(
                stderr=(
                    "fatal: Authentication failed for "
                    "'https://user:ghp_abcdefghijklmnopqrstuvwxyz0123456789@github.com/org/repo.git'\n"
                    "Authorization: Bearer sk-abcdefghijklmnopqrstuvwxyz012345\n"
                ),
                returncode=1,
            )
        return Result("")

    plugin._run = runner
    result = json.loads(plugin._sync({"direction": "pull"}))
    assert result.get("ok") is False
    blob = json.dumps(result)
    assert "ghp_abcdefghijklmnopqrstuvwxyz0123456789" not in blob
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" not in blob
    assert "user:" not in blob or "[REDACTED]" in blob
    assert "[REDACTED]" in blob
