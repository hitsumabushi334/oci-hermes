from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

DESIGN_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = DESIGN_ROOT / "config" / "router.yml"


@dataclass(frozen=True)
class RouterConfig:
    model: str
    api_key_env: str
    threshold: float
    timeout_seconds: float
    history_messages: int
    entry_profile: str
    caller_profile: str
    candidates: dict[str, str]
    instructions: str = "担当を一つ選ぶ"


def load_router_config(path: str | Path | None = None) -> RouterConfig:
    config_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, Mapping):
        raise ValueError("router config must be a mapping")
    candidates_raw = raw.get("candidates") or {}
    if not isinstance(candidates_raw, Mapping):
        raise ValueError("router candidates must be a mapping")
    candidates = {str(k): str(v) for k, v in candidates_raw.items()}
    timeout = float(raw.get("timeout_seconds", 3.0))
    if not (0 < timeout <= 3.0):
        raise ValueError("timeout_seconds must be in (0, 3.0]")
    history_messages = int(raw.get("history_messages", 4))
    if history_messages < 0:
        raise ValueError("history_messages must be >= 0")
    return RouterConfig(
        model=str(raw.get("model", "jev-latest")),
        api_key_env=str(raw.get("api_key_env", "TYPESAFE_API_KEY")),
        threshold=float(raw.get("threshold", 0.6)),
        timeout_seconds=timeout,
        history_messages=history_messages,
        entry_profile=str(raw.get("entry_profile", "general")),
        caller_profile=str(raw.get("caller_profile", "router")),
        candidates=candidates,
        instructions=str(raw.get("instructions", "担当を一つ選ぶ")),
    )
