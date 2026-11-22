"""Discord secret injection domain: policy, typed-command detection, and the authorized `.env` write."""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from runtime.profile_env import (
    profile_env_lock,
    read_profile_env_names,
    set_profile_env,
)

logger = logging.getLogger(__name__)

REDACTED = "[redacted secret command]"
MAX_VALUE_CHARS = 4000

_PREFIXES = frozenset({"/secret", "/secrets", "!secret", "!secrets"})
# Profile ids and names are bounded so "profile:NAME" fits a Discord select option (100 chars),
# and profiles are capped at one select (25 options).
_PROFILE_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
MAX_PROFILES = 25
# A Discord message holds 2000 characters.
_MAX_MESSAGE_CHARS = 2000
# Only credential-shaped names: platform allowlists, trust/TLS toggles and endpoints
# (SIGNAL_ALLOWED_USERS, EMAIL_IMAP_TLS_VERIFY, BROWSER_CDP_URL, ...) never qualify.
_CREDENTIAL_SUFFIXES = ("_TOKEN", "_KEY", "_SECRET", "_PASSWORD")
_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_FORBIDDEN_NAMES = frozenset(
    {
        "PATH", "HOME", "USER", "SHELL", "TMPDIR", "LANG", "BROWSER", "EDITOR",
        "API_SERVER_KEY",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    }
)
# Loader/interpreter hooks, Hermes and gateway platform config (allowlists, bot tokens),
# and tool-runtime knobs such as the opencli CDP endpoint.
_FORBIDDEN_PREFIXES = (
    "LD_", "DYLD_", "PYTHON", "NODE_", "NPM_CONFIG_", "UV_", "PIP_", "GIT_", "LC_",
    "HERMES_", "TERMINAL_", "GATEWAY_", "API_SERVER_", "DISCORD_", "SLACK_", "TELEGRAM_", "OPENCLI_",
)
_FORBIDDEN_SUFFIXES = ("_BOT_TOKEN", "_PROXY")


class SecretPolicyError(ValueError):
    pass


def _is_secret_line(line: str) -> bool:
    head = line.split(None, 1)
    return bool(head) and head[0].lower() in _PREFIXES


def is_secret_message(text: str | None) -> bool:
    """A typed secret command on any line; Discord puts attachment text before the body."""
    return bool(text) and any(_is_secret_line(line) for line in text.splitlines())


def _mentions_secret(line: str) -> bool:
    return any(token.lower() in _PREFIXES for token in line.split())


def strip_secret_lines(text: str) -> str:
    """Redact context lines naming a secret command anywhere; backfill prefixes each line with `[author] `."""
    return "\n".join(REDACTED if _mentions_secret(line) else line for line in text.split("\n"))


@dataclass(frozen=True)
class SecretPolicy:
    allowed_user_ids: frozenset[str] = frozenset()
    profiles: frozenset[str] = frozenset()


def protected_name(name: str) -> bool:
    """Names Discord may never write, change or remove: anything not credential-shaped,
    plus loader, network trust and platform credentials such as bot tokens."""
    return (
        not name.endswith(_CREDENTIAL_SUFFIXES)
        or name in _FORBIDDEN_NAMES
        or name.startswith(_FORBIDDEN_PREFIXES)
        or name.endswith(_FORBIDDEN_SUFFIXES)
    )


def load_secret_policy(doc: Mapping[str, Any]) -> SecretPolicy:
    if not isinstance(doc, Mapping) or doc.get("schema_version") != 2:
        raise SecretPolicyError("secrets.yml schema_version must be 2")
    users = doc.get("allowed_user_ids") or []
    if not isinstance(users, list) or not all(isinstance(u, str) and u for u in users):
        raise SecretPolicyError("allowed_user_ids must be a list of strings")
    profiles = doc.get("profiles") or []
    if not isinstance(profiles, list) or len(profiles) > MAX_PROFILES:
        raise SecretPolicyError(f"profiles must be a list of at most {MAX_PROFILES} profile ids")
    for profile in profiles:
        if not isinstance(profile, str) or not _PROFILE_RE.fullmatch(profile):
            raise SecretPolicyError("invalid profile id")
    return SecretPolicy(frozenset(users), frozenset(profiles))


def can_offer_profile(profile_id: str, offered: int) -> bool:
    """Whether ``profile_id`` can join a policy that already offers ``offered`` profiles."""
    return bool(_PROFILE_RE.fullmatch(profile_id)) and offered < MAX_PROFILES


def profile_home(hermes_home: Path, profile_id: str) -> Path:
    # General is a named profile too: its channel routes to profiles/general, not the root gateway home.
    return hermes_home / "profiles" / profile_id


def _name_problem(name: str) -> str | None:
    # Never echo an invalid name: a value pasted into the name field must not come back.
    if not _NAME_RE.fullmatch(name):
        return "名前は英大文字で始まる英大文字・数字・_ だけで、64 文字以内にしてください。"
    if not name.endswith(_CREDENTIAL_SUFFIXES):
        return "名前は _TOKEN / _KEY / _SECRET / _PASSWORD のどれかで終わる必要があります。"
    if protected_name(name):
        return f"{name} は Discord から変更できない名前です。"
    return None


def _value_problem(value: str) -> str | None:
    if not value.strip():
        return "値が空です。"
    # Hermes splits .env with str.splitlines(), which also breaks on U+2028, U+0085 and friends.
    if value.splitlines() != [value] or any(unicodedata.category(ch) in ("Cc", "Zl", "Zp") for ch in value):
        return "値は1行で、制御文字を含めずに入力してください。"
    if len(value) > MAX_VALUE_CHARS:
        return f"値は{MAX_VALUE_CHARS}文字以内で入力してください。"
    # Hermes' .env tokenizer unwraps a leading quote and drops an unquoted " #..." tail,
    # so either would not read back the value as typed.
    if value.strip()[0] in "'\"":
        return "値を引用符で囲まないでください。"
    if re.search(r"\s#", value):
        return "値に「空白の直後の #」を含めることはできません。"
    return None


_DONE = {"set": "登録", "update": "更新", "unset": "削除"}


class SecretService:
    """Every Discord entry point (slash command, modal submit) goes through here.

    Callers pass the Discord user id; it is checked on each call, including the modal
    submit, so a modal opened by an admin cannot be submitted by someone else, and a
    selection tampered on the client is re-validated. Values are never logged or returned.
    """

    def __init__(self, policy: SecretPolicy, hermes_home: Path) -> None:
        self._policy = policy
        self._home = hermes_home

    def _allowed(self, user_id: str) -> bool:
        return str(user_id) in self._policy.allowed_user_ids

    def profile_choices(self, user_id: str) -> list[str]:
        return sorted(self._policy.profiles) if self._allowed(user_id) else []

    def _names(self, profile: str) -> set[str]:
        names = read_profile_env_names(profile_home(self._home, profile))
        return {name for name in names if _NAME_RE.fullmatch(name) and not protected_name(name)}

    def registered(self, user_id: str, profile: str | None = None) -> list[tuple[str, str]]:
        """(profile, name) pairs Discord may update or unset, never values."""
        return [
            (p, name)
            for p in self.profile_choices(user_id)
            if profile in (None, "", p)
            for name in sorted(self._names(p))
        ]

    def refusal(self, user_id: str, profile: str | None) -> str | None:
        if not self._allowed(user_id):
            logger.info("secret_command outcome=refused_sender")
            return "この操作は許可されていません。"
        if profile is not None and profile not in self._policy.profiles:
            logger.info("secret_command outcome=refused_profile")
            return "その Profile には Secret を設定できません。"
        return None

    def _change(self, action: str, user_id: str, profile: str, name: str, value: str | None) -> str:
        refusal = self.refusal(user_id, profile) or _name_problem(name)
        if refusal:
            return refusal
        if value is not None:
            problem = _value_problem(value)
            if problem:
                logger.info("secret_command action=%s profile=%s name=%s outcome=invalid_value", action, profile, name)
                return problem
        try:
            home = profile_home(self._home, profile)
            if action == "set":
                # A profile Bot Admin just registered may have no home until its first secret.
                home.mkdir(mode=0o700, parents=True, exist_ok=True)
            with profile_env_lock(home):
                exists = name in self._names(profile)
                if action == "set" and exists:
                    return f"{name} は {profile} に登録済みです。変更は update を使ってください。"
                if action != "set" and not exists:
                    return f"{name} は {profile} に登録されていません。追加は set を使ってください。"
                set_profile_env(home, name, None if value is None else value.strip())
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "secret_command action=%s profile=%s name=%s outcome=failed error=%s",
                action, profile, name, type(exc).__name__,
            )
            return "Secret の書き込みに失敗しました。"
        logger.info("secret_command action=%s profile=%s name=%s outcome=ok", action, profile, name)
        return f"{profile} の {name} を{_DONE[action]}しました。"

    def set(self, user_id: str, profile: str, name: str, value: str) -> str:
        return self._change("set", user_id, profile, name, value)

    def update(self, user_id: str, profile: str, name: str, value: str) -> str:
        return self._change("update", user_id, profile, name, value)

    def unset(self, user_id: str, profile: str, name: str) -> str:
        return self._change("unset", user_id, profile, name, None)

    def list(self, user_id: str, profile: str | None = None) -> list[str]:
        """Registered names as a Markdown list, split into messages that each fit Discord."""
        refusal = self.refusal(user_id, profile or None)
        if refusal:
            return [refusal]
        try:
            pairs = self.registered(user_id, profile)
        except OSError as exc:
            logger.error("secret_command action=list outcome=failed error=%s", type(exc).__name__)
            return ["Secret の一覧取得に失敗しました。"]
        if not pairs:
            return ["登録されている Secret はありません。"]
        lines: list[str] = []
        previous = None
        for p, name in pairs:  # registered() groups by profile
            if p != previous:
                lines.append(f"**{p}**")
                previous = p
            lines.append(f"- `{name}`")
        chunks = [""]
        for line in lines:
            if len(chunks[-1]) + len(line) + 1 > _MAX_MESSAGE_CHARS:
                chunks.append("")
            chunks[-1] += line + "\n"
        return [chunk.rstrip("\n") for chunk in chunks]
