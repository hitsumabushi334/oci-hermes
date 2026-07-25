"""Hermes model-provider plugin for the loopback Cursor adapter."""

from providers import register_provider
from providers.base import ProviderProfile


register_provider(
    ProviderProfile(
        name="cursor",
        aliases=("cursor-proxy", "cursor-adapter"),
        api_mode="chat_completions",
        display_name="Cursor via Hermes Adapter",
        description="Cursor models through the fail-closed Hermes tool-call adapter",
        env_vars=("HERMES_CURSOR_ADAPTER_KEY", "HERMES_CURSOR_ADAPTER_BASE_URL"),
        base_url="http://127.0.0.1:8764/v1",
        auth_type="api_key",
        supports_vision=False,
        fallback_models=("cursor-auto@1", "cursor-confidential@1"),
        default_aux_model="cursor-auto@1",
    )
)
