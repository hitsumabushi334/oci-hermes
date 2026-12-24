from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

DESIGN_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = DESIGN_ROOT / "config" / "router.yml"
DEMO_PROFILES = ("general", "calendar", "researcher")
DEFAULT_DOMAIN_CHANGE_INSTRUCTIONS = (
    "直前の担当は「{current}」（{description}）。"
    "最新の依頼は、この担当の能力範囲を明確に離れ、別の担当の能力を必要とするか"
)
DEFAULT_STATE_TTL_SECONDS = 604800
_PROVIDER_DEFAULTS = {
    "gemini": ("gemini-decision-2", "GEMINI_API_KEY"),
    "typesafe": ("jev-latest", "TYPESAFE_API_KEY"),
}


def demo_enabled() -> bool:
    return os.getenv("HERMES_INTERVIEW_DEMO") == "1"


@dataclass(frozen=True)
class RouterConfig:
    model: str
    api_key_env: str
    # First routing decision in a thread; ``threshold`` is the legacy name.
    threshold: float
    timeout_seconds: float
    history_messages: int
    entry_profile: str
    caller_profile: str
    candidates: dict[str, str]
    instructions: str = "担当を一つ選ぶ"
    switch_threshold: float = 0.8
    domain_change_threshold: float = 0.8
    domain_change_target_threshold: float = 0.6
    domain_change_instructions: str = DEFAULT_DOMAIN_CHANGE_INSTRUCTIONS
    handoff_max_messages: int = 6
    handoff_max_chars: int = 6000
    # Persisted sticky-routing metadata older than this is ignored and purged.
    state_ttl_seconds: int = DEFAULT_STATE_TTL_SECONDS
    provider: str = "gemini"

    @property
    def initial_threshold(self) -> float:
        return self.threshold


def _probability(raw: Mapping[str, Any], name: str, default: float) -> float:
    value = float(raw.get(name, default))
    if not (0.0 <= value <= 1.0):
        raise ValueError(f"{name} must be in [0, 1]")
    return value


def load_router_config(path: str | Path | None = None) -> RouterConfig:
    config_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, Mapping):
        raise ValueError("router config must be a mapping")
    legacy_jev = str(raw.get("model", "")).startswith("jev-") or raw.get("api_key_env") == "TYPESAFE_API_KEY"
    provider = raw.get("provider", "typesafe" if legacy_jev else "gemini")
    if not isinstance(provider, str) or provider not in _PROVIDER_DEFAULTS:
        raise ValueError("router provider must be gemini or typesafe")
    default_model, default_key = _PROVIDER_DEFAULTS[provider]
    candidates_raw = raw.get("candidates") or {}
    if not isinstance(candidates_raw, Mapping):
        raise ValueError("router candidates must be a mapping")
    candidates = {str(k): str(v) for k, v in candidates_raw.items()}
    if path is None and demo_enabled():
        candidates = {profile: candidates[profile] for profile in DEMO_PROFILES if profile in candidates}
    timeout = float(raw.get("timeout_seconds", 3.0))
    if not (0 < timeout <= 3.0):
        raise ValueError("timeout_seconds must be in (0, 3.0]")
    history_messages = int(raw.get("history_messages", 4))
    if history_messages < 0:
        raise ValueError("history_messages must be >= 0")
    initial_threshold = _probability(raw, "initial_threshold", float(raw.get("threshold", 0.6)))
    switch_threshold = _probability(raw, "switch_threshold", 0.8)
    if switch_threshold < initial_threshold:
        raise ValueError("switch_threshold must be >= initial_threshold")
    handoff_max_messages = int(raw.get("handoff_max_messages", 6))
    handoff_max_chars = int(raw.get("handoff_max_chars", 6000))
    if handoff_max_messages < 0 or handoff_max_chars < 0:
        raise ValueError("handoff limits must be >= 0")
    state_raw = raw.get("state") or {}
    if not isinstance(state_raw, Mapping):
        raise TypeError("router state must be a mapping")
    state_ttl = state_raw.get("ttl_seconds", DEFAULT_STATE_TTL_SECONDS)
    if isinstance(state_ttl, bool) or not isinstance(state_ttl, int) or state_ttl <= 0:
        raise ValueError("state.ttl_seconds must be a positive integer")
    return RouterConfig(
        model=str(raw.get("model", default_model)),
        api_key_env=str(raw.get("api_key_env", default_key)),
        threshold=initial_threshold,
        timeout_seconds=timeout,
        history_messages=history_messages,
        entry_profile=str(raw.get("entry_profile", "general")),
        caller_profile=str(raw.get("caller_profile", "router")),
        candidates=candidates,
        instructions=str(raw.get("instructions", "担当を一つ選ぶ")),
        switch_threshold=switch_threshold,
        domain_change_threshold=_probability(raw, "domain_change_threshold", 0.8),
        domain_change_target_threshold=_probability(raw, "domain_change_target_threshold", 0.6),
        domain_change_instructions=str(
            raw.get("domain_change_instructions", DEFAULT_DOMAIN_CHANGE_INSTRUCTIONS)
        ),
        handoff_max_messages=handoff_max_messages,
        handoff_max_chars=handoff_max_chars,
        state_ttl_seconds=state_ttl,
        provider=provider,
    )
