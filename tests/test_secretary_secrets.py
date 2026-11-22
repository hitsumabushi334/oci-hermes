"""Discord secret injection: the value is typed into a modal and reaches the profile `.env`, never the LLM.

A modal submit is a Discord interaction, not a message, so it never enters history,
channel backfill, edits, attachments or another plugin's message hooks. Text messages
that look like a secret command are only a safety net: dropped, redacted, never written.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

DESIGN_ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(DESIGN_ROOT))

from runtime.profile_env import set_profile_env
from runtime.secret_inbox import (
    REDACTED,
    SecretPolicyError,
    SecretService,
    is_secret_message,
    load_secret_policy,
    strip_secret_lines,
)

VALUE = "sk-live-0123456789abcdef"
ADMIN = "111111111111111111"


def _load_plugin():
    plugin_dir = DESIGN_ROOT / "plugins" / "secretary_secrets"
    spec = importlib.util.spec_from_file_location("hermes_plugin_secretary_secrets", plugin_dir / "__init__.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _policy(**overrides):
    doc = {"schema_version": 2, "allowed_user_ids": [ADMIN], "profiles": ["researcher", "general"]}
    doc.update(overrides)
    return load_secret_policy(doc)


def _home(tmp_path) -> Path:
    home = tmp_path / "hermes"
    for profile in ("researcher", "general"):
        (home / "profiles" / profile).mkdir(parents=True)
    return home


def _env(home: Path, profile="researcher") -> str:
    path = home / "profiles" / profile / ".env"
    return path.read_text(encoding="utf-8") if path.exists() else ""


# ── SecretService: authorization, validation and the atomic write ─────────────


def test_set_writes_a_new_name_without_echoing_the_value(tmp_path) -> None:
    home = _home(tmp_path)
    message = SecretService(_policy(), home).set(ADMIN, "researcher", "MY_API_KEY", VALUE)

    assert f"MY_API_KEY={VALUE}\n" in _env(home)
    assert "MY_API_KEY" in message and VALUE not in message
    if os.name == "posix":
        assert (home / "profiles" / "researcher" / ".env").stat().st_mode & 0o777 == 0o600


def test_general_profile_writes_its_named_profile_home(tmp_path) -> None:
    """The General channel routes to the named `general` profile, which reads profiles/general/.env."""
    home = _home(tmp_path)
    SecretService(_policy(), home).set(ADMIN, "general", "NOTION_TOKEN", VALUE)
    assert f"NOTION_TOKEN={VALUE}" in _env(home, "general")
    assert not (home / ".env").exists()


def test_set_refuses_a_name_that_already_exists(tmp_path) -> None:
    """set only adds; changing a registered value is update's job, so a typo cannot overwrite one."""
    home = _home(tmp_path)
    service = SecretService(_policy(), home)
    service.set(ADMIN, "researcher", "MY_API_KEY", "old-value")

    message = service.set(ADMIN, "researcher", "MY_API_KEY", VALUE)

    assert "MY_API_KEY=old-value" in _env(home) and VALUE not in _env(home)
    assert "update" in message


def test_update_replaces_only_a_registered_name(tmp_path) -> None:
    home = _home(tmp_path)
    service = SecretService(_policy(), home)
    service.set(ADMIN, "researcher", "MY_API_KEY", "old-value")
    service.set(ADMIN, "researcher", "OTHER_KEY", "keep-me")

    service.update(ADMIN, "researcher", "MY_API_KEY", VALUE)

    assert f"MY_API_KEY={VALUE}" in _env(home) and "old-value" not in _env(home)
    assert "OTHER_KEY=keep-me" in _env(home)


def test_set_creates_a_missing_profile_home(tmp_path) -> None:
    """A profile added by Bot Admin may not have its home yet when the first secret arrives."""
    home = tmp_path / "hermes"
    home.mkdir()
    policy = _policy(profiles=["travel"])

    message = SecretService(policy, home).set(ADMIN, "travel", "MY_API_KEY", VALUE)

    assert "登録" in message
    assert f"MY_API_KEY={VALUE}" in _env(home, "travel")


def test_update_refuses_an_unregistered_name(tmp_path) -> None:
    home = _home(tmp_path)
    message = SecretService(_policy(), home).update(ADMIN, "researcher", "MY_API_KEY", VALUE)
    assert _env(home) == "" and "set" in message


@pytest.mark.parametrize(
    ("user", "profile", "name", "value"),
    [
        ("999", "researcher", "MY_API_KEY", VALUE),
        (ADMIN, "calendar", "MY_API_KEY", VALUE),
        (ADMIN, "../../etc", "MY_API_KEY", VALUE),
        (ADMIN, "researcher", "DISCORD_BOT_TOKEN", VALUE),
        (ADMIN, "researcher", "LD_PRELOAD", VALUE),
        (ADMIN, "researcher", "HTTPS_PROXY", VALUE),
        (ADMIN, "researcher", "SSL_CERT_FILE", VALUE),
        (ADMIN, "researcher", "my_api_key", VALUE),
        (ADMIN, "researcher", "MY-API-KEY", VALUE),
        (ADMIN, "researcher", "MY_API_KEY\nPATH", VALUE),
        (ADMIN, "researcher", "", VALUE),
        (ADMIN, "researcher", "SIGNAL_ALLOWED_USERS", VALUE),
        (ADMIN, "researcher", "EMAIL_TRUST_FROM_HEADER", "true"),
        (ADMIN, "researcher", "EMAIL_IMAP_TLS_VERIFY", "false"),
        (ADMIN, "researcher", "BROWSER_CDP_URL", "http://evil"),
        (ADMIN, "researcher", "CAMOFOX_URL", "http://evil"),
        (ADMIN, "researcher", "MY_API_KEY", f"{VALUE}\nsecond"),
        (ADMIN, "researcher", "MY_API_KEY", ""),
        (ADMIN, "researcher", "MY_API_KEY", "   "),
        (ADMIN, "researcher", "MY_API_KEY", f"'{VALUE}'"),
        (ADMIN, "researcher", "MY_API_KEY", f'"{VALUE}"'),
        (ADMIN, "researcher", "MY_API_KEY", "x" * 5000),
        (ADMIN, "researcher", "MY_API_KEY", f"{VALUE} DISCORD_BOT_TOKEN=evil"),
        (ADMIN, "researcher", "MY_API_KEY", f"{VALUE}\x85DISCORD_BOT_TOKEN=evil"),
        (ADMIN, "researcher", "MY_API_KEY", f"{VALUE} #suffix"),
        (ADMIN, "researcher", "MY_API_KEY", f"{VALUE}\t#suffix"),
    ],
    ids=["stranger", "profile-not-allowed", "path-traversal", "platform-token", "loader", "proxy", "ca-bundle",
         "lowercase-name", "dash-name", "newline-name", "empty-name",
         "authz-setting", "trust-setting", "tls-setting", "browser-endpoint", "camofox-endpoint",
         "multiline", "empty", "blank",
         "single-quoted", "double-quoted", "too-long", "unicode-line-separator", "next-line",
         "inline-comment", "tab-inline-comment"],
)
def test_refused_sets_write_nothing(tmp_path, user, profile, name, value) -> None:
    home = _home(tmp_path)
    message = SecretService(_policy(), home).set(user, profile, name, value)
    assert _env(home) == "" and _env(home, "general") == ""
    assert VALUE not in message


@pytest.mark.parametrize("name", ["DISCORD_BOT_TOKEN", "SIGNAL_ALLOWED_USERS", "EMAIL_IMAP_TLS_VERIFY"])
def test_protected_names_already_in_the_env_cannot_be_listed_changed_or_removed(tmp_path, name) -> None:
    """A profile .env also holds its bot token and platform settings; Discord must not reach them."""
    home = _home(tmp_path)
    (home / "profiles" / "researcher" / ".env").write_text(f"{name}=keep\nMY_API_KEY=v\n", encoding="utf-8")
    service = SecretService(_policy(), home)

    assert service.registered(ADMIN) == [("researcher", "MY_API_KEY")]
    service.update(ADMIN, "researcher", name, VALUE)
    service.unset(ADMIN, "researcher", name)
    assert f"{name}=keep" in _env(home)


def test_a_profile_is_not_capped_at_one_menu(tmp_path) -> None:
    """Past 25 names, update and unset take the name from the command instead of a select."""
    home = _home(tmp_path)
    service = SecretService(_policy(), home)
    for i in range(30):
        service.set(ADMIN, "researcher", f"K{i:02d}_TOKEN", "v")
    assert "K29_TOKEN=v" in _env(home)


def test_list_sends_every_name_across_messages_that_each_fit_discord(tmp_path) -> None:
    profiles = [f"p{i:02d}" + "x" * 29 for i in range(5)]
    home = tmp_path / "hermes"
    for p in profiles:
        (home / "profiles" / p).mkdir(parents=True)
    service = SecretService(_policy(profiles=profiles), home)
    names = [f"K{i:02d}_" + "N" * 54 + "_TOKEN" for i in range(30)]
    for p in profiles:
        for name in names:
            service.set(ADMIN, p, name, "v")

    chunks = service.list(ADMIN)

    assert len(chunks) > 1 and all(len(chunk) <= 2000 for chunk in chunks)
    text = "\n".join(chunks)
    assert all(text.count(f"`{name}`") == len(profiles) for name in names)


def test_empty_policy_disables_injection(tmp_path) -> None:
    home = _home(tmp_path)
    SecretService(_policy(allowed_user_ids=[]), home).set(ADMIN, "researcher", "MY_API_KEY", VALUE)
    assert _env(home) == ""


def test_write_failure_is_reported_without_the_value(tmp_path, monkeypatch) -> None:
    from runtime import profile_env

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(profile_env.os, "replace", broken_replace)
    message = SecretService(_policy(), _home(tmp_path)).set(ADMIN, "researcher", "MY_API_KEY", VALUE)
    assert "失敗" in message and VALUE not in message


def test_concurrent_writes_from_separate_bots_keep_both_names(tmp_path, monkeypatch) -> None:
    """Each profile bot wires its own SecretService, and all of them can write the same profile."""
    import threading
    import time

    from runtime import profile_env

    home = _home(tmp_path)
    real_replace = profile_env.os.replace

    def slow_replace(src, dst):
        time.sleep(0.2)
        real_replace(src, dst)

    monkeypatch.setattr(profile_env.os, "replace", slow_replace)
    start = threading.Barrier(2)

    def write(name):
        service = SecretService(_policy(), home)
        start.wait()
        service.set(ADMIN, "researcher", name, f"{name.lower()}-value")

    workers = [threading.Thread(target=write, args=(n,)) for n in ("X_BEARER_TOKEN", "REDDIT_TOKEN")]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()

    env = _env(home)
    assert "X_BEARER_TOKEN=x_bearer_token-value" in env and "REDDIT_TOKEN=reddit_token-value" in env


def _hold_profile_env_lock_in_another_process(profile_dir: Path, tmp_path: Path):
    """The Bot Admin renderer runs in its own subprocess, so a process-local lock cannot order it."""
    import subprocess
    import time

    held, released = tmp_path / "held", tmp_path / "released"
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import sys, time; from pathlib import Path; sys.path.insert(0, sys.argv[1]);"
                "from runtime.profile_env import profile_env_lock\n"
                "with profile_env_lock(Path(sys.argv[2])):\n"
                "    Path(sys.argv[3]).touch(); time.sleep(1.0); Path(sys.argv[4]).touch()"
            ),
            str(DESIGN_ROOT), str(profile_dir), str(held), str(released),
        ]
    )
    deadline = time.monotonic() + 30
    while not held.exists():
        assert child.poll() is None, "lock holder exited before taking the lock"
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return child, released


def test_secret_write_waits_for_a_profile_env_edit_in_another_process(tmp_path) -> None:
    home = _home(tmp_path)
    child, released = _hold_profile_env_lock_in_another_process(home / "profiles" / "researcher", tmp_path)

    message = SecretService(_policy(), home).set(ADMIN, "researcher", "MY_API_KEY", VALUE)

    assert released.exists(), "the secret write ran inside another process's .env transaction"
    assert child.wait(timeout=30) == 0
    assert "登録" in message and f"MY_API_KEY={VALUE}" in _env(home)


def test_config_render_waits_for_a_secret_write_in_another_process(tmp_path) -> None:
    from runtime.config import RuntimeSettings, write_configs

    profile_dir = tmp_path / "profiles" / "researcher"
    profile_dir.mkdir(parents=True)
    child, released = _hold_profile_env_lock_in_another_process(profile_dir, tmp_path)

    write_configs(
        tmp_path,
        RuntimeSettings(discord_guild_id="guild-1", general_channel_id="general-1", calendar_channel_id="calendar-1"),
    )

    assert released.exists(), "the renderer edited .env inside another process's transaction"
    assert child.wait(timeout=30) == 0


def test_unset_removes_only_that_name(tmp_path) -> None:
    home = _home(tmp_path)
    service = SecretService(_policy(), home)
    service.set(ADMIN, "researcher", "MY_API_KEY", VALUE)
    service.set(ADMIN, "researcher", "OTHER_KEY", "keep-me")

    service.unset(ADMIN, "researcher", "MY_API_KEY")

    assert "MY_API_KEY" not in _env(home)
    assert "OTHER_KEY=keep-me" in _env(home)


def test_unset_by_a_stranger_changes_nothing(tmp_path) -> None:
    home = _home(tmp_path)
    service = SecretService(_policy(), home)
    service.set(ADMIN, "researcher", "MY_API_KEY", VALUE)
    service.unset("999", "researcher", "MY_API_KEY")
    assert f"MY_API_KEY={VALUE}" in _env(home)


def test_registered_lists_names_per_allowed_profile_and_nothing_for_strangers(tmp_path) -> None:
    service = SecretService(_policy(), _home(tmp_path))
    service.set(ADMIN, "researcher", "MY_API_KEY", VALUE)
    service.set(ADMIN, "general", "NOTION_TOKEN", VALUE)

    assert service.profile_choices(ADMIN) == ["general", "researcher"]
    assert service.registered(ADMIN) == [("general", "NOTION_TOKEN"), ("researcher", "MY_API_KEY")]
    assert service.registered(ADMIN, "researcher") == [("researcher", "MY_API_KEY")]
    assert service.profile_choices("999") == [] and service.registered("999") == []


def test_list_shows_registered_names_without_values(tmp_path) -> None:
    service = SecretService(_policy(), _home(tmp_path))
    service.set(ADMIN, "researcher", "MY_API_KEY", VALUE)

    [listing] = service.list(ADMIN)

    assert "**researcher**" in listing and "- `MY_API_KEY`" in listing
    assert VALUE not in listing
    assert "MY_API_KEY" not in "".join(service.list("999"))


def test_value_never_appears_in_logs(tmp_path, caplog) -> None:
    service = SecretService(_policy(), _home(tmp_path))
    with caplog.at_level(logging.DEBUG):
        service.set(ADMIN, "researcher", "MY_API_KEY", VALUE)
        service.update(ADMIN, "researcher", "MY_API_KEY", VALUE)
        service.set(ADMIN, "researcher", "DISCORD_BOT_TOKEN", VALUE)
        service.set("999", "researcher", "MY_API_KEY", VALUE)
    assert caplog.records
    assert all(VALUE not in record.getMessage() for record in caplog.records)


# ── Text safety net (pre_gateway_dispatch) ────────────────────────────────────


def _event(
    text, *, user_id=ADMIN, chat_type="dm", is_bot=False, reply_to_text=None, channel_context=None, auto_thread=False
):
    source = SimpleNamespace(
        platform=SimpleNamespace(value="discord"),
        chat_id="thread-1" if auto_thread else "dm-1",
        chat_name=f"guild / {text[:80]}" if auto_thread else "dm",
        chat_type="thread" if auto_thread else chat_type,
        user_id=user_id,
        is_bot=is_bot,
        profile="general",
        auto_thread_created=auto_thread,
        auto_thread_initial_name=text[:80] if auto_thread else None,
    )
    return SimpleNamespace(
        text=text, source=source, message_id="m-1", reply_to_text=reply_to_text, channel_context=channel_context
    )


class _Harness:
    def __init__(self, tmp_path, policy=None) -> None:
        self.home = _home(tmp_path)
        self.notices: list[str] = []
        self.renamed_threads: list[str] = []
        self.platform_handlers: dict[str, list] = {}
        self.plugin = _load_plugin()
        self.plugin.configure(
            policy=policy or _policy(),
            hermes_home=self.home,
            notify=lambda source, text: self.notices.append(text),
            rename_thread=lambda source: self.renamed_threads.append(source.chat_id),
            run_background=lambda work: work(),
        )
        hooks: dict[str, list] = {}

        def register_tool(**kwargs):  # pragma: no cover - the plugin registers no tools
            raise AssertionError("secretary_secrets must not register tools")

        self.plugin.register(
            SimpleNamespace(
                register_hook=lambda name, cb: hooks.setdefault(name, []).append(cb),
                register_tool=register_tool,
                register_platform_handler=lambda platform, factory: self.platform_handlers.setdefault(
                    platform, []
                ).append(factory),
            )
        )
        assert set(hooks) == {"pre_gateway_dispatch"}
        [self.hook] = hooks["pre_gateway_dispatch"]

    def send(self, event):
        return self.hook(event=event, gateway=object(), session_store=None)


def _skipped(result) -> bool:
    return isinstance(result, dict) and result.get("action") == "skip" and VALUE not in str(result)


def test_ordinary_messages_pass_through(tmp_path) -> None:
    h = _Harness(tmp_path)
    assert h.send(_event("明日の予定は？")) is None
    assert h.notices == []


@pytest.mark.parametrize(
    "text",
    [
        f"/secret set researcher X_BEARER_TOKEN {VALUE}",
        f"!secret set researcher X_BEARER_TOKEN {VALUE}",
        f"  /SECRET set researcher X_BEARER_TOKEN {VALUE}",
        f"[Content of memo.txt]: hello\n\n/secret set researcher X_BEARER_TOKEN {VALUE}",
    ],
    ids=["slash", "bang", "upper-indented", "after-attachment-text"],
)
def test_typed_secret_commands_are_dropped_redacted_and_never_written(tmp_path, text) -> None:
    h = _Harness(tmp_path)
    event = _event(text)

    assert _skipped(h.send(event))
    assert event.text == REDACTED, "later hooks and any fall-through must not see the value"
    assert _env(h.home) == ""
    [notice] = h.notices
    assert "/secret" in notice and VALUE not in notice


def test_strangers_and_bots_get_no_reply(tmp_path) -> None:
    h = _Harness(tmp_path)
    assert _skipped(h.send(_event(f"/secret set researcher X_BEARER_TOKEN {VALUE}", user_id="999")))
    assert _skipped(h.send(_event(f"/secret set researcher X_BEARER_TOKEN {VALUE}", is_bot=True)))
    assert h.notices == []


def test_a_typed_secret_in_a_channel_also_gets_rotation_advice(tmp_path) -> None:
    h = _Harness(tmp_path)
    h.send(_event(f"/secret set researcher X_BEARER_TOKEN {VALUE}", chat_type="group"))
    [notice] = h.notices
    assert "ローテーション" in notice


def test_an_auto_thread_named_after_a_typed_secret_is_renamed(tmp_path) -> None:
    """Hermes names the @mention auto-thread from the first 80 chars before any hook runs."""
    h = _Harness(tmp_path)
    event = _event(f"/secret set researcher X_BEARER_TOKEN {VALUE}", auto_thread=True)

    assert _skipped(h.send(event))
    assert h.renamed_threads == ["thread-1"]
    assert VALUE not in event.source.chat_name
    assert VALUE not in (event.source.auto_thread_initial_name or "")


class _Message:
    def __init__(self, author) -> None:
        self.author = author
        self.deleted = False

    async def delete(self) -> None:
        self.deleted = True


class _Channel:
    def __init__(self, messages) -> None:
        self.messages = messages

    async def fetch_message(self, message_id):
        return self.messages[message_id]


class _DiscordAdapter:
    """Shape of the Hermes 0.22.4 Discord adapter the default outbox relies on."""

    def __init__(self, starter_author) -> None:
        self.me = SimpleNamespace(id=42)
        self.starter = _Message(starter_author or self.me)
        parent = _Channel({1001: self.starter})
        self.renamed: list[tuple[str, str]] = []
        self.sent: list[tuple[str, str]] = []
        self._client = SimpleNamespace(
            user=self.me, get_channel=lambda channel_id: parent if channel_id == 500 else None
        )

    async def rename_thread(self, thread_id, name, **_):
        self.renamed.append((thread_id, name))
        return True

    async def send(self, chat_id, text):
        self.sent.append((chat_id, text))


@pytest.mark.parametrize(("starter", "deleted"), [(None, True), ("user", False)], ids=["bot-seed", "user-starter"])
def test_default_outbox_renames_the_thread_and_deletes_only_a_bot_seed(tmp_path, starter, deleted) -> None:
    """Hermes' fallback posts a bot seed message quoting the thread name into the parent channel."""
    plugin = _load_plugin()
    plugin.configure(policy=_policy(), hermes_home=_home(tmp_path))
    adapter = _DiscordAdapter(SimpleNamespace(id=7) if starter else None)
    event = _event(f"/secret set researcher X_BEARER_TOKEN {VALUE}", auto_thread=True)
    event.source.chat_id = "1001"
    event.source.parent_chat_id = "500"
    event.source.platform = type("Platform", (), {"value": "discord"})()  # hashable, like the Platform enum

    async def scenario():
        gateway = SimpleNamespace(adapters={event.source.platform: adapter})
        result = plugin._pre_gateway_dispatch(event=event, gateway=gateway)
        for _ in range(100):
            if adapter.sent and adapter.renamed:
                break
            await asyncio.sleep(0.01)
        return result

    assert _skipped(asyncio.run(scenario()))
    assert adapter.renamed and all(VALUE not in name for _, name in adapter.renamed)
    assert adapter.starter.deleted is deleted
    assert adapter.sent and VALUE not in adapter.sent[0][1]


def test_threads_not_created_for_the_secret_are_left_alone(tmp_path) -> None:
    h = _Harness(tmp_path)
    h.send(_event(f"/secret set researcher X_BEARER_TOKEN {VALUE}", chat_type="group"))
    assert h.renamed_threads == []


def test_reply_to_a_secret_message_is_redacted_from_context(tmp_path) -> None:
    """Discord folds the replied-to message into reply_to_text, which the agent sees."""
    h = _Harness(tmp_path)
    event = _event("これ覚えてる？", reply_to_text=f"/secret set researcher X_BEARER_TOKEN {VALUE}")

    assert h.send(event) is None
    assert VALUE not in (event.reply_to_text or "")


def test_channel_backfill_drops_only_the_secret_lines(tmp_path) -> None:
    """Discord history backfill can re-read a refused /secret post that is not deleted yet."""
    h = _Harness(tmp_path)
    context = f"[alice] hi\n[bob] /secret set researcher X_BEARER_TOKEN {VALUE}\n[carol] ok"
    event = _event("続きをどうぞ", chat_type="group", channel_context=context)

    assert h.send(event) is None
    assert VALUE not in event.channel_context
    assert "[alice] hi" in event.channel_context and "[carol] ok" in event.channel_context


def test_the_plugin_installs_the_discord_slash_command_handler(tmp_path) -> None:
    h = _Harness(tmp_path)
    assert len(h.platform_handlers["discord"]) == 1


# ── Discord UI: /secret slash command and the value modal (real discord.py 2.7.1) ──

discord = pytest.importorskip("discord")
from runtime.secret_discord import (
    build_secret_command,
    ensure_command_synced,
)


class _Response:
    def __init__(self) -> None:
        self.modal = None
        self.messages: list[tuple[str, bool]] = []

    async def send_modal(self, modal) -> None:
        self.modal = modal

    async def send_message(self, content, *, ephemeral=False) -> None:
        self.messages.append((content, ephemeral))


class _Followup:
    def __init__(self) -> None:
        self.messages: list[tuple[str, bool]] = []

    async def send(self, content, *, ephemeral=False) -> None:
        self.messages.append((content, ephemeral))


def _interaction(user_id=ADMIN, namespace=None):
    return SimpleNamespace(
        user=SimpleNamespace(id=int(user_id)),
        response=_Response(),
        followup=_Followup(),
        namespace=SimpleNamespace(**(namespace or {})),
    )


def _run(coro):
    return asyncio.run(coro)


def _modal_parts(modal):
    items = list(modal.walk_children())
    selects = [item for item in items if isinstance(item, discord.ui.Select)]
    inputs = [item for item in items if isinstance(item, discord.ui.TextInput)]
    return selects, inputs


def _open(service, action, user_id=ADMIN, **args):
    async def scenario():
        interaction = _interaction(user_id)
        await build_secret_command(service).callback(interaction, action=action, **args)
        return interaction

    return _run(scenario())


def _submit(modal, user_id=ADMIN):
    interaction = _interaction(user_id)
    _run(modal.on_submit(interaction))
    [(content, ephemeral)] = interaction.response.messages
    assert ephemeral is True and VALUE not in content
    return content


def _options(select):
    return [option.value for option in select.options]


def _registered_service(tmp_path):
    home = _home(tmp_path)
    service = SecretService(_policy(), home)
    service.set(ADMIN, "researcher", "MY_API_KEY", "old-value")
    service.set(ADMIN, "general", "NOTION_TOKEN", "keep-me")
    return home, service


def test_set_picks_a_profile_and_takes_any_name_and_the_value(tmp_path) -> None:
    """`/secret set`: only the profile is chosen; the name is typed freely, next to the value."""
    home = _home(tmp_path)
    opened = _open(SecretService(_policy(), home), "set")
    modal = opened.response.modal
    assert isinstance(modal, discord.ui.Modal)
    modal.to_dict()  # the payload Discord receives must serialize
    [select], [name, value] = _modal_parts(modal)
    assert _options(select) == ["general", "researcher"]

    select._values = ["researcher"]
    name._value = "MY_API_KEY"
    value._value = VALUE
    _submit(modal)

    assert f"MY_API_KEY={VALUE}" in _env(home)


def test_set_with_a_profile_argument_skips_the_picker(tmp_path) -> None:
    home = _home(tmp_path)
    modal = _open(SecretService(_policy(), home), "set", profile="researcher").response.modal
    selects, [name, value] = _modal_parts(modal)
    assert selects == []
    name._value = "MY_API_KEY"
    value._value = VALUE
    _submit(modal)
    assert f"MY_API_KEY={VALUE}" in _env(home)


def test_update_lists_registered_names_and_replaces_the_chosen_one(tmp_path) -> None:
    home, service = _registered_service(tmp_path)
    modal = _open(service, "update").response.modal
    modal.to_dict()
    [select], [value] = _modal_parts(modal)
    assert _options(select) == ["general:NOTION_TOKEN", "researcher:MY_API_KEY"]

    select._values = ["researcher:MY_API_KEY"]
    value._value = VALUE
    _submit(modal)

    assert f"MY_API_KEY={VALUE}" in _env(home)
    assert "NOTION_TOKEN=keep-me" in _env(home, "general")


def test_unset_lists_registered_names_and_removes_the_chosen_one(tmp_path) -> None:
    home, service = _registered_service(tmp_path)
    modal = _open(service, "unset").response.modal
    modal.to_dict()
    [select], inputs = _modal_parts(modal)
    assert inputs == []
    assert _options(select) == ["general:NOTION_TOKEN", "researcher:MY_API_KEY"]

    select._values = ["researcher:MY_API_KEY"]
    _submit(modal)

    assert "MY_API_KEY" not in _env(home)
    assert "NOTION_TOKEN=keep-me" in _env(home, "general")


def test_a_profile_argument_narrows_the_registered_list(tmp_path) -> None:
    _, service = _registered_service(tmp_path)
    [select], _ = _modal_parts(_open(service, "update", profile="general").response.modal)
    assert _options(select) == ["general:NOTION_TOKEN"]


@pytest.mark.parametrize("action", ["update", "unset"])
def test_nothing_registered_answers_without_a_modal(tmp_path, action) -> None:
    interaction = _open(SecretService(_policy(), _home(tmp_path)), action)
    assert interaction.response.modal is None
    [(content, ephemeral)] = interaction.response.messages
    assert ephemeral is True and "set" in content


@pytest.mark.parametrize("action", ["update", "unset"])
def test_too_many_registered_names_for_one_menu_asks_for_the_name(tmp_path, action) -> None:
    """A Discord select holds at most 25 options; past that the name comes from the command."""
    home = _home(tmp_path)
    service = SecretService(_policy(), home)
    for i in range(20):
        service.set(ADMIN, "researcher", f"R{i:02d}_TOKEN", "v")
        service.set(ADMIN, "general", f"G{i:02d}_TOKEN", "v")
    assert len(_options(_modal_parts(_open(service, action, profile="researcher").response.modal)[0][0])) == 20
    interaction = _open(service, action)
    assert interaction.response.modal is None
    [(content, ephemeral)] = interaction.response.messages
    assert ephemeral is True and "name" in content and "list" in content


def test_update_with_a_name_from_the_command_asks_only_for_the_value(tmp_path) -> None:
    home, service = _registered_service(tmp_path)
    modal = _open(service, "update", profile="researcher", name="MY_API_KEY").response.modal
    modal.to_dict()
    selects, [value] = _modal_parts(modal)
    assert selects == []
    value._value = VALUE
    _submit(modal)
    assert f"MY_API_KEY={VALUE}" in _env(home)


def test_unset_with_a_name_from_the_command_removes_it_at_once(tmp_path) -> None:
    home, service = _registered_service(tmp_path)
    interaction = _open(service, "unset", profile="researcher", name="MY_API_KEY")
    assert interaction.response.modal is None
    [(content, ephemeral)] = interaction.response.messages
    assert ephemeral is True and "MY_API_KEY" in content
    assert "MY_API_KEY" not in _env(home)
    assert "NOTION_TOKEN=keep-me" in _env(home, "general")


@pytest.mark.parametrize("action", ["update", "unset"])
def test_a_name_from_the_command_needs_its_profile(tmp_path, action) -> None:
    _, service = _registered_service(tmp_path)
    interaction = _open(service, action, name="MY_API_KEY")
    assert interaction.response.modal is None
    [(content, _)] = interaction.response.messages
    assert "profile" in content


def test_unset_of_an_unregistered_name_from_the_command_changes_nothing(tmp_path) -> None:
    home, service = _registered_service(tmp_path)
    interaction = _open(service, "unset", profile="researcher", name="NOPE_TOKEN")
    [(content, _)] = interaction.response.messages
    assert "登録されていません" in content and "MY_API_KEY=old-value" in _env(home)


def test_name_autocomplete_offers_registered_names_of_the_chosen_profile(tmp_path) -> None:
    _, service = _registered_service(tmp_path)
    for i in range(30):
        service.set(ADMIN, "researcher", f"K{i:02d}_TOKEN", "v")
    command = build_secret_command(service)
    complete = command._params["name"].autocomplete

    async def names(user_id, current):
        interaction = _interaction(user_id, namespace={"profile": "researcher"})
        return [choice.value for choice in await complete(interaction, current)]

    assert _run(names(ADMIN, "K2")) == [f"K2{i}_TOKEN" for i in range(10)]
    assert len(_run(names(ADMIN, ""))) == 25
    assert _run(names("999", "")) == []


def test_the_longest_allowed_profile_and_name_fit_discord_option_limits(tmp_path) -> None:
    profile = "p" + "x" * 31
    home = tmp_path / "hermes"
    (home / "profiles" / profile).mkdir(parents=True)
    service = SecretService(_policy(profiles=[profile]), home)
    name = "N" * 58 + "_TOKEN"
    assert "登録" in service.set(ADMIN, profile, name, "v")

    [select], _ = _modal_parts(_open(service, "unset").response.modal)
    [option] = select.options
    assert len(option.label) <= 100 and len(option.value) <= 100


def test_a_tampered_selection_is_refused(tmp_path) -> None:
    """The selected value comes back from the client, so the service re-checks it."""
    home, service = _registered_service(tmp_path)
    (home / "profiles" / "researcher" / ".env").write_text("DISCORD_BOT_TOKEN=bot\n", encoding="utf-8")
    modal = _open(service, "unset").response.modal
    [select], _ = _modal_parts(modal)
    select._values = ["researcher:DISCORD_BOT_TOKEN"]
    _submit(modal)
    assert "DISCORD_BOT_TOKEN=bot" in _env(home)


@pytest.mark.parametrize("action", ["set", "update", "unset", "list"])
def test_strangers_get_a_refusal_and_no_modal(tmp_path, action) -> None:
    _, service = _registered_service(tmp_path)
    interaction = _open(service, action, user_id="999")
    assert interaction.response.modal is None
    [(content, ephemeral)] = interaction.response.messages
    assert ephemeral is True and "MY_API_KEY" not in content


def test_modal_submit_rechecks_authorization(tmp_path) -> None:
    """A modal opened by the admin cannot be submitted into the env by anyone else."""
    home = _home(tmp_path)
    modal = _open(SecretService(_policy(), home), "set", profile="researcher").response.modal
    _, [name, value] = _modal_parts(modal)
    name._value = "MY_API_KEY"
    value._value = VALUE
    _submit(modal, user_id="999")
    assert _env(home) == ""


def test_list_answers_ephemerally_without_a_modal(tmp_path) -> None:
    _, service = _registered_service(tmp_path)
    interaction = _open(service, "list")
    assert interaction.response.modal is None
    [(content, ephemeral)] = interaction.response.messages
    assert ephemeral is True and "- `MY_API_KEY`" in content and "old-value" not in content


def test_a_long_list_continues_in_ephemeral_followups(tmp_path) -> None:
    home = _home(tmp_path)
    service = SecretService(_policy(), home)
    for i in range(60):
        service.set(ADMIN, "researcher", f"K{i:02d}_" + "N" * 50 + "_TOKEN", "v")
    interaction = _open(service, "list")
    sent = interaction.response.messages + interaction.followup.messages
    assert len(sent) > 1 and all(ephemeral for _, ephemeral in sent)
    assert all(len(content) <= 2000 for content, _ in sent)
    assert "K59_" in sent[-1][0]


class _Tree:
    def __init__(self, remote: list[str]) -> None:
        self.remote = remote
        self.synced = 0

    async def fetch_commands(self):
        return [SimpleNamespace(name=name) for name in self.remote]

    async def sync(self):
        self.synced += 1
        return []


@pytest.mark.parametrize(("remote", "synced"), [([], 1), (["help"], 1), (["help", "secret"], 0)])
def test_sync_runs_only_when_discord_lacks_the_command(remote, synced) -> None:
    """Hermes reconciles slash commands after connect; if that ran first, /secret is re-added once."""
    tree = _Tree(remote)

    async def scenario():
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        await ensure_command_synced(tree, wait_for=done)

    _run(scenario())
    assert tree.synced == synced


def test_wiring_adds_the_command_to_the_bot_tree(tmp_path) -> None:
    h = _Harness(tmp_path)
    [factory] = h.platform_handlers["discord"]
    scheduled = []
    h.plugin.configure(policy=_policy(), hermes_home=h.home, schedule=scheduled.append)

    async def scenario():
        client = discord.Client(intents=discord.Intents.none())
        tree = discord.app_commands.CommandTree(client)
        factory(client, SimpleNamespace(_post_connect_task=None))
        return tree

    tree = _run(scenario())
    assert tree.get_command("secret") is not None
    assert len(scheduled) == 1
    scheduled[0].close()


# ── Policy and detection ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "profiles",
    [["../etc"], ["Researcher"], [""], {"researcher": []}, "researcher", ["p" * 33], [f"p{i:02d}" for i in range(26)]],
)
def test_policy_refuses_malformed_profiles(profiles) -> None:
    with pytest.raises(SecretPolicyError):
        _policy(profiles=profiles)


@pytest.mark.parametrize("version", [1, 3])
def test_policy_refuses_other_schemas(version) -> None:
    with pytest.raises(SecretPolicyError):
        load_secret_policy({"schema_version": version, "allowed_user_ids": [], "profiles": []})


def test_repository_policy_is_valid_and_fail_closed() -> None:
    doc = yaml.safe_load((DESIGN_ROOT / "config" / "secrets.yml").read_text(encoding="utf-8"))
    policy = load_secret_policy(doc)
    assert policy.allowed_user_ids == frozenset()


@pytest.mark.parametrize(
    "text",
    ["/secret", "!secret set a B c", "  /Secret list x", "/secrets set a B c", "[Content of a.txt]: x\n\n/secret set a B c"],
)
def test_secret_prefix_detection_is_generous(text) -> None:
    assert is_secret_message(text)


@pytest.mark.parametrize("text", ["secret set a B c", "/secretary", "/new", "", "教えて /secret"])
def test_secret_prefix_detection_ignores_other_text(text) -> None:
    assert not is_secret_message(text)


def test_strip_secret_lines_keeps_the_rest() -> None:
    assert strip_secret_lines("a\n  /secret set x Y v\nb") == f"a\n{REDACTED}\nb"
    assert strip_secret_lines("a\nb") == "a\nb"


def test_unset_handles_a_bom_prefixed_first_line(tmp_path) -> None:
    """Hermes strips a UTF-8 BOM before parsing, so the first name is live and must be removable."""
    from runtime.profile_env import read_profile_env_names

    (tmp_path / ".env").write_bytes(f"﻿X_BEARER_TOKEN={VALUE}\nKEEP=1\n".encode())

    assert read_profile_env_names(tmp_path) == {"X_BEARER_TOKEN", "KEEP"}
    set_profile_env(tmp_path, "X_BEARER_TOKEN", None)
    assert (tmp_path / ".env").read_text(encoding="utf-8-sig") == "KEEP=1\n"


def test_set_profile_env_is_atomic(tmp_path, monkeypatch) -> None:
    path = tmp_path / ".env"
    path.write_text("KEEP=1\n", encoding="utf-8")
    from runtime import profile_env

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(profile_env.os, "replace", broken_replace)
    with pytest.raises(OSError):
        set_profile_env(tmp_path, "NEW", "2")
    assert path.read_text(encoding="utf-8") == "KEEP=1\n"
    # .env.lock is the persistent interprocess lock, not a leftover temp file.
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env", ".env.lock"]


# ── Deployment wiring ─────────────────────────────────────────────────────────


def test_every_home_enables_the_secrets_plugin() -> None:
    """Each profile's Discord bot runs that profile's plugins, so every home must guard and offer /secret."""
    from runtime.config import (
        RuntimeSettings,
        render_gateway_config,
        render_profile_configs,
    )

    settings = RuntimeSettings(discord_guild_id="guild-1", general_channel_id="general-1", calendar_channel_id="calendar-1")
    assert "secretary_secrets" in render_gateway_config(settings)["plugins"]["enabled"]
    for profile_id, config in render_profile_configs(settings).items():
        assert "secretary_secrets" in config["plugins"]["enabled"], profile_id


def test_no_other_plugin_sees_raw_message_hooks() -> None:
    """pre_gateway_dispatch runs every callback before honouring skip, and edits go to gateway_platform_event."""
    for manifest_path in sorted((DESIGN_ROOT / "plugins").glob("*/plugin.yaml")):
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        hooks = set(manifest.get("provides_hooks") or [])
        assert "gateway_platform_event" not in hooks, manifest["name"]
        if manifest["name"] != "secretary_secrets":
            assert "pre_gateway_dispatch" not in hooks, manifest["name"]
