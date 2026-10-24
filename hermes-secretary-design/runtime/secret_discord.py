"""Discord `/secret` slash command and its modals (discord.py 2.7.1, the Hermes 0.22.4 pin).

A modal submit is an interaction, not a message: it is never stored in a session,
backfilled, edited, or passed to message hooks, and its reply is ephemeral.

- set: pick a profile (unless given), type any name and the value.
- update: pick a registered name, type the new value.
- unset: pick a registered name.
- list: registered names, never values.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable
from typing import Any

import discord
from discord import app_commands

from runtime.secret_inbox import MAX_VALUE_CHARS, SecretService

logger = logging.getLogger(__name__)

COMMAND_NAME = "secret"
_ACTIONS = [
    app_commands.Choice(name="set（新しく登録する）", value="set"),
    app_commands.Choice(name="update（登録済みの値を変える）", value="update"),
    app_commands.Choice(name="unset（登録済みのものを消す）", value="unset"),
    app_commands.Choice(name="list（登録済みの一覧）", value="list"),
]
_TITLES = {"set": "Secret を登録", "update": "Secret を更新", "unset": "Secret を削除"}
_MAX_SELECT_OPTIONS = 25
_MAX_NAME_CHARS = 64

Target = tuple[str, str]


def _select(options: list[discord.SelectOption], placeholder: str) -> discord.ui.Select[SecretModal]:
    return discord.ui.Select(placeholder=placeholder, options=options)


def _text(*, max_length: int, placeholder: str | None = None) -> discord.ui.TextInput[SecretModal]:
    return discord.ui.TextInput(
        style=discord.TextStyle.short, required=True, max_length=max_length, placeholder=placeholder
    )


class SecretModal(discord.ui.Modal):
    """set takes `profiles`; update and unset take registered `targets`."""

    def __init__(
        self,
        service: SecretService,
        action: str,
        *,
        profiles: list[str] | None = None,
        targets: list[Target] | None = None,
        fixed: Target | None = None,
        name: str | None = None,
    ) -> None:
        super().__init__(title=_TITLES[action], timeout=300)
        self._service = service
        self._action = action
        self._profiles = profiles or []
        self._fixed = fixed
        self._picker: discord.ui.Select[SecretModal] | None = None
        self._name: discord.ui.TextInput[SecretModal] | None = None
        self._value: discord.ui.TextInput[SecretModal] | None = None

        if action == "set":
            if len(self._profiles) > 1:
                self._picker = _select([discord.SelectOption(label=p, value=p) for p in self._profiles], "Profile を選ぶ")
                self.add_item(discord.ui.Label(text="Profile", component=self._picker))
            self._name = _text(max_length=_MAX_NAME_CHARS, placeholder="例: MY_API_KEY")
            self._name.default = name
            self.add_item(discord.ui.Label(text="名前", component=self._name))
        elif fixed is not None:
            self.add_item(discord.ui.TextDisplay(f"**{fixed[0]}** / `{fixed[1]}`"))
        else:
            options = [discord.SelectOption(label=f"{p} / {n}", value=f"{p}:{n}") for p, n in targets or []]
            self._picker = _select(options, "Secret を選ぶ")
            self.add_item(discord.ui.Label(text="対象", component=self._picker))
        if action != "unset":
            self._value = _text(max_length=MAX_VALUE_CHARS)
            self.add_item(discord.ui.Label(text="値", component=self._value))

    def _target(self) -> Target:
        if self._action == "set":
            assert self._name is not None
            profile = self._picker.values[0] if self._picker else self._profiles[0]
            return profile, self._name.value.strip()
        if self._fixed is not None:
            return self._fixed
        assert self._picker is not None
        profile, _, name = self._picker.values[0].partition(":")
        return profile, name

    async def on_submit(self, interaction: discord.Interaction) -> None:
        user_id = str(interaction.user.id)
        profile, name = self._target()
        # The service re-checks the user, the profile and the name: selections come back from the client.
        if self._action == "unset":
            message = await asyncio.to_thread(self._service.unset, user_id, profile, name)
        else:
            assert self._value is not None
            write = self._service.set if self._action == "set" else self._service.update
            message = await asyncio.to_thread(write, user_id, profile, name, self._value.value)
        await interaction.response.send_message(message, ephemeral=True)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: Any = None) -> None:
        # The default handler logs the traceback; keep only the class name so no value can surface.
        logger.error("secret_modal_failed error=%s", type(error).__name__)
        if not interaction.response.is_done():
            await interaction.response.send_message("Secret の操作に失敗しました。", ephemeral=True)


def _respond(
    service: SecretService, action: str, user_id: str, profile: str | None, name: str | None
) -> SecretModal | str:
    """The modal to open, or the reply text. unset with a name from the command acts at once."""
    if action == "set":
        profiles = [profile] if profile else service.profile_choices(user_id)
        return SecretModal(service, action, profiles=profiles, name=name)
    if name:
        if not profile:
            return "name を指定するときは profile も指定してください。"
        if action == "unset":
            return service.unset(user_id, profile, name)
        if (profile, name) not in service.registered(user_id, profile):
            return f"{name} は {profile} に登録されていません。追加は set を使ってください。"
        return SecretModal(service, action, fixed=(profile, name))
    targets = service.registered(user_id, profile)
    if not targets:
        return "登録されている Secret はありません。追加は set を使ってください。"
    if len(targets) > _MAX_SELECT_OPTIONS:
        return (
            f"候補が {_MAX_SELECT_OPTIONS} 件を超えています。profile と name を指定してください"
            "（name は入力すると候補が出ます。一覧は list で確認できます）。"
        )
    return SecretModal(service, action, targets=targets)


def build_secret_command(service: SecretService) -> app_commands.Command[Any, ..., None]:
    @app_commands.command(name=COMMAND_NAME, description="Profile の Secret を管理する（値は入力欄にだけ入力する）")
    @app_commands.describe(
        action="操作",
        profile="対象の Profile（省略すると入力欄で選ぶ / すべて表示）",
        name="Secret の名前（update / unset で直接指定する。set では入力欄に入る）",
    )
    @app_commands.choices(action=_ACTIONS)
    async def secret(
        interaction: discord.Interaction, action: str, profile: str | None = None, name: str | None = None
    ) -> None:
        user_id = str(interaction.user.id)
        refusal = service.refusal(user_id, profile or None)
        if refusal:
            await interaction.response.send_message(refusal, ephemeral=True)
            return
        if action == "list":
            first, *rest = await asyncio.to_thread(service.list, user_id, profile)
            await interaction.response.send_message(first, ephemeral=True)
            for chunk in rest:
                await interaction.followup.send(chunk, ephemeral=True)
            return
        reply = await asyncio.to_thread(_respond, service, action, user_id, profile, (name or "").strip() or None)
        if isinstance(reply, str):
            await interaction.response.send_message(reply, ephemeral=True)
            return
        await interaction.response.send_modal(reply)

    @secret.autocomplete("profile")
    async def _profiles(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        profiles = service.profile_choices(str(interaction.user.id))
        return [app_commands.Choice(name=p, value=p) for p in profiles if p.startswith(current or "")][:25]

    @secret.autocomplete("name")
    async def _names(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        profile = getattr(interaction.namespace, "profile", None) or None
        prefix = (current or "").upper()
        pairs = await asyncio.to_thread(service.registered, str(interaction.user.id), profile)
        names = sorted({n for _, n in pairs if n.startswith(prefix)})
        return [app_commands.Choice(name=n, value=n) for n in names][:_MAX_SELECT_OPTIONS]

    return secret


async def ensure_command_synced(tree: Any, *, wait_for: Awaitable[Any] | None = None) -> None:
    """Re-add `/secret` once if Hermes' own post-connect reconcile ran before it was on the tree.

    Hermes wires plugin handlers right after READY, racing its slash-command reconcile,
    which deletes remote commands missing from the tree. Waiting for it, then syncing only
    when Discord lacks the command, converges without touching the rate-limited bucket
    on every restart.
    """
    try:
        if wait_for is not None:
            await asyncio.wait([asyncio.ensure_future(wait_for)])
        remote = await tree.fetch_commands()
        if not any(getattr(command, "name", None) == COMMAND_NAME for command in remote):
            await tree.sync()
            logger.info("secret_command_synced")
    except Exception as exc:  # noqa: BLE001
        logger.warning("secret_command_sync_failed error=%s", type(exc).__name__)
