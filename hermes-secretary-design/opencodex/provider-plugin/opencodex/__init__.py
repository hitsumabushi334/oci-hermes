"""Hermes model-provider plugin for the loopback OpenCodex gateway."""

from __future__ import annotations

from providers import register_provider
from providers.base import ProviderProfile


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
