"""Hermes model-provider plugin for the loopback OpenCodex gateway."""

from __future__ import annotations

import os
from pathlib import Path

from providers import register_provider
from providers.base import ProviderProfile


def _load_local_key_for_hermes(env: dict[str, str]) -> None:
    if str(env.get("HERMES_OPENCODEX_KEY", "") or "").strip():
        return
    key_path = str(env.get("HERMES_OPENCODEX_KEY_FILE", "") or "").strip()
    if not key_path:
        return
    try:
        key = Path(key_path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RuntimeError("OPENCODEX_KEY_FILE_UNREADABLE") from exc
    if not key:
        raise RuntimeError("OPENCODEX_KEY_FILE_EMPTY")
    env["HERMES_OPENCODEX_KEY"] = key


_load_local_key_for_hermes(os.environ)

register_provider(
    ProviderProfile(
        name="opencodex",
        aliases=(),
        api_mode="codex_responses",
        display_name="OpenCodex",
        description="OpenCodex models through the Hermes loopback gateway",
        env_vars=("HERMES_OPENCODEX_KEY",),
        base_url="http://127.0.0.1:10100/v1",
        auth_type="api_key",
        supports_vision=False,
        fallback_models=(),
        default_aux_model="",
    )
)
