"""Discord secret injection (Hermes 0.22.4).

Values are typed into the `/secret` modal: an interaction, never a message, so they
never reach sessions, history or the LLM. Typed text that looks like a secret command
is only a safety net. ``pre_gateway_dispatch`` runs every callback before honouring
skip and fails OPEN when one raises, so a match is redacted in place and always
skipped, and nothing is written from text.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

from runtime.secret_inbox import (
    REDACTED,
    SecretPolicy,
    SecretService,
    is_secret_message,
    load_secret_policy,
    strip_secret_lines,
)

logger = logging.getLogger(__name__)

SKIP = {"action": "skip", "reason": "secretary_secrets"}
_GUIDE = "Secret はスラッシュコマンド /secret で入力欄を開いて入力してください。この投稿は処理せず、AI にも渡していません。投稿は削除してください。"
_ROTATE = "チャンネルに投稿された値は他の人に見えた可能性があります。その Secret はローテーションしてください。"

_THREAD_NAME = "secret (redacted)"

Notify = Callable[[Any, str], None]
RenameThread = Callable[[Any], None]

_policy: SecretPolicy | None = None
_hermes_home: Path | None = None
_notify: Notify | None = None
_rename_thread: RenameThread | None = None
_run_background: Callable[[Callable[[], None]], None] | None = None
_schedule: Callable[[Coroutine[Any, Any, None]], Any] | None = None


def configure(
    *, policy=None, hermes_home=None, notify=None, rename_thread=None, run_background=None, schedule=None
) -> None:
    global _policy, _hermes_home, _notify, _rename_thread, _run_background, _schedule
    _policy, _hermes_home, _notify, _rename_thread = policy, hermes_home, notify, rename_thread
    _run_background, _schedule = run_background, schedule


def register(ctx) -> None:
    ctx.register_hook("pre_gateway_dispatch", _pre_gateway_dispatch)
    ctx.register_platform_handler("discord", _wire_discord)


def _get_policy() -> SecretPolicy:
    global _policy
    if _policy is None:
        try:
            import yaml

            from runtime.config import CONFIG_DIR

            doc = yaml.safe_load((CONFIG_DIR / "secrets.yml").read_text(encoding="utf-8"))
            _policy = load_secret_policy(doc)
        except Exception as exc:  # noqa: BLE001
            logger.error("secret_policy_load_failed error=%s", type(exc).__name__)
            _policy = SecretPolicy()
    return _policy


def _home() -> Path:
    return _hermes_home or Path(os.environ["HERMES_HOME"])


def _command_tree(bot: Any) -> Any:
    tree = getattr(bot, "tree", None)
    return tree if tree is not None else bot._connection._command_tree


def _wire_discord(bot: Any, adapter: Any) -> None:
    from runtime.secret_discord import build_secret_command, ensure_command_synced

    tree = _command_tree(bot)
    tree.add_command(build_secret_command(SecretService(_get_policy(), _home())), override=True)
    schedule = _schedule or asyncio.get_running_loop().create_task
    schedule(ensure_command_synced(tree, wait_for=getattr(adapter, "_post_connect_task", None)))


def _start_thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="secretary-secrets", daemon=True).start()


async def _scrub_thread(adapter: Any, source: Any) -> None:
    """Rename the auto-thread, and delete the bot's seed message that quotes its old name.

    A thread started from a message shares that message's id. Hermes' fallback posts a
    bot seed message into the parent channel when the direct create fails; the user's own
    starter message cannot be deleted by the bot and is left to the user.
    """
    try:
        await adapter.rename_thread(source.chat_id, _THREAD_NAME)
        client = adapter._client
        parent_id = int(source.parent_chat_id)
        parent = client.get_channel(parent_id) or await client.fetch_channel(parent_id)
        starter = await parent.fetch_message(int(source.chat_id))
        if starter.author == client.user:
            await starter.delete()
    except Exception as exc:  # noqa: BLE001
        logger.warning("secret_thread_scrub_failed error=%s", type(exc).__name__)


def _gateway_outbox(gateway: Any) -> tuple[Notify, RenameThread]:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = getattr(gateway, "_loop", None)

    def submit(source: Any, make: Callable[[Any], Coroutine[Any, Any, Any]]) -> None:
        adapters = getattr(gateway, "adapters", None) or {}
        adapter = adapters.get(getattr(source, "platform", None))
        if adapter is None or loop is None or not loop.is_running():
            logger.warning("secret_ack_undelivered")
            return
        asyncio.run_coroutine_threadsafe(make(adapter), loop)

    def notify(source: Any, text: str) -> None:
        submit(source, lambda adapter: adapter.send(source.chat_id, text))

    def rename_thread(source: Any) -> None:
        submit(source, lambda adapter: _scrub_thread(adapter, source))

    return notify, rename_thread


def _guide(source: Any, policy: SecretPolicy, notify: Notify, rename_thread: RenameThread) -> None:
    if getattr(source, "auto_thread_created", False):
        try:
            rename_thread(source)
        except Exception as exc:  # noqa: BLE001
            logger.warning("secret_thread_rename_failed error=%s", type(exc).__name__)
    platform = getattr(getattr(source, "platform", None), "value", None)
    if platform != "discord" or getattr(source, "is_bot", False) or str(source.user_id) not in policy.allowed_user_ids:
        logger.info("secret_text outcome=dropped_silently")
        return
    in_dm = source.chat_type == "dm"
    logger.warning("secret_text outcome=dropped dm=%s", in_dm)
    try:
        notify(source, _GUIDE if in_dm else f"{_GUIDE}\n{_ROTATE}")
    except Exception as exc:  # noqa: BLE001
        logger.warning("secret_ack_undelivered error=%s", type(exc).__name__)


def _redact_source(source: Any) -> None:
    """Hermes names an @mention auto-thread after the message before any hook runs."""
    if getattr(source, "auto_thread_created", False):
        source.chat_name = _THREAD_NAME
        source.auto_thread_initial_name = _THREAD_NAME


def _redact_context(event: Any) -> None:
    for attr in ("reply_to_text", "channel_context"):
        value = getattr(event, attr, None)
        if isinstance(value, str):
            setattr(event, attr, strip_secret_lines(value))


def _pre_gateway_dispatch(event: Any = None, gateway: Any = None, session_store: Any = None, **_: Any):
    try:
        _redact_context(event)
    except Exception as exc:  # noqa: BLE001
        logger.warning("secret_context_redaction_failed error=%s", type(exc).__name__)
    if not is_secret_message(getattr(event, "text", None)):
        return None
    try:
        event.text = REDACTED
        source, policy = event.source, _get_policy()
        _redact_source(source)
        notify, rename_thread = _gateway_outbox(gateway)
        notify, rename_thread = _notify or notify, _rename_thread or rename_thread
        (_run_background or _start_thread)(lambda: _guide(source, policy, notify, rename_thread))
    except BaseException as exc:  # noqa: BLE001
        logger.error("secret_dispatch_failed error=%s", type(exc).__name__)
    return dict(SKIP)
