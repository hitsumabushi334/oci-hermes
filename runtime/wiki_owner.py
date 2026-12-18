from __future__ import annotations

import re
from collections.abc import Mapping


_NON_INGRESS_PLATFORMS = {"api_server", "cli", "cron", "local", "subagent"}


def owner_identities(value: object) -> dict[str, list[str]]:
    if not isinstance(value, Mapping) or not value:
        raise ValueError("shared Wiki owner_identities must map ingress names to nonempty sender ID lists")
    for platform, ids in value.items():
        if (
            not isinstance(platform, str) or not re.fullmatch(r"[a-z][a-z0-9_-]*", platform)
            or platform in _NON_INGRESS_PLATFORMS or not isinstance(ids, list) or not ids
            or any(
                not isinstance(sender, str) or not sender or len(sender) > 200
                or sender != sender.strip() or sender.startswith("bot:")
                or (platform == "discord" and not re.fullmatch(r"[0-9]+", sender))
                for sender in ids
            )
        ):
            raise ValueError("invalid shared Wiki owner_identities entry; quote sender IDs")
    return dict(value)


def is_owner_turn(identities, *, platform, agent_context, author_id, author_is_bot):
    if not (
        agent_context == "primary"
        and isinstance(platform, str) and platform not in _NON_INGRESS_PLATFORMS
        and author_is_bot is False
        and isinstance(author_id, str) and bool(author_id) and not author_id.startswith("bot:")
        and author_id in identities.get(platform, ())
    ):
        return False
    from gateway.session_context import bound_session_key, get_session_env

    return (
        # Synthetic gateway wakes can inherit the session owner's ID but have no inbound reply anchor.
        bool(bound_session_key())
        and get_session_env("HERMES_SESSION_PLATFORM") == platform
        and get_session_env("HERMES_SESSION_USER_ID") == author_id
        and bool(get_session_env("HERMES_SESSION_MESSAGE_ID"))
    )
