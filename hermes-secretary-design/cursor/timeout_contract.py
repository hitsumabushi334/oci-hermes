"""Shared timeout contract for the Cursor adapter and proxy supervisor."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

MAX_TURN_SECONDS = 900
MAX_BRIDGE_TIMEOUT_MS = 900_000

TURN_ENV = "HERMES_CURSOR_MAX_TURN_SECONDS"
BRIDGE_ENV = "CURSOR_BRIDGE_TIMEOUT_MS"


@dataclass(frozen=True)
class TimeoutPair:
    max_turn_seconds: int
    bridge_timeout_ms: int


def _parse_turn_seconds(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{TURN_ENV} must be an integer, got {raw!r}") from exc
    if value <= 0 or value > MAX_TURN_SECONDS:
        raise ValueError(
            f"{TURN_ENV} must be between 1 and {MAX_TURN_SECONDS}, got {value}"
        )
    return value


def _parse_bridge_timeout_ms(raw: str) -> int:
    value = raw.strip()
    if not value:
        raise ValueError(f"{BRIDGE_ENV} must be a positive integer")
    try:
        timeout_ms = int(value)
    except ValueError as exc:
        raise ValueError(f"{BRIDGE_ENV} must be a positive integer") from exc
    if timeout_ms <= 0:
        raise ValueError(f"{BRIDGE_ENV} must be a positive integer")
    if timeout_ms > MAX_BRIDGE_TIMEOUT_MS:
        raise ValueError(f"{BRIDGE_ENV} must not exceed {MAX_BRIDGE_TIMEOUT_MS}")
    return timeout_ms


def resolve_timeout_pair(env: Mapping[str, str]) -> TimeoutPair:
    """Resolve paired adapter and proxy bridge timeouts from environment."""
    raw_turn = env.get(TURN_ENV)
    if raw_turn is None:
        max_turn_seconds = MAX_TURN_SECONDS
    else:
        max_turn_seconds = _parse_turn_seconds(raw_turn)

    raw_bridge = env.get(BRIDGE_ENV)
    if raw_bridge is None:
        bridge_timeout_ms = max_turn_seconds * 1000
    else:
        bridge_timeout_ms = _parse_bridge_timeout_ms(raw_bridge)

    minimum_bridge_ms = max_turn_seconds * 1000
    if bridge_timeout_ms < minimum_bridge_ms:
        raise ValueError(
            f"{BRIDGE_ENV} must be at least {minimum_bridge_ms} "
            f"({TURN_ENV}={max_turn_seconds} * 1000)"
        )

    return TimeoutPair(
        max_turn_seconds=max_turn_seconds,
        bridge_timeout_ms=bridge_timeout_ms,
    )
