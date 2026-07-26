"""State file API for Cursor provider Alias fail-closed availability."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

STATE_FILENAME = "cursor-provider-availability.json"
STATE_ENV_VAR = "HERMES_CURSOR_PROVIDER_AVAILABILITY_FILE"


@dataclass(frozen=True)
class ProviderAvailabilityState:
    available: bool
    reason: str
    timestamp: str


def resolve_state_path(environ: dict[str, str] | None = None) -> Path:
    """Resolve the Cursor provider availability state file path."""
    env = os.environ if environ is None else environ
    override = env.get(STATE_ENV_VAR, "").strip()
    if override:
        return Path(override)
    hermes_home = env.get("HERMES_HOME", "").strip()
    if hermes_home:
        return Path(hermes_home) / "state" / STATE_FILENAME
    return Path.home() / ".cache" / "hermes-secretary" / STATE_FILENAME


def _utc_timestamp() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _write_state(state: ProviderAvailabilityState, path: Path) -> ProviderAvailabilityState:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = asdict(state)
    staging = path.with_suffix(f"{path.suffix}.tmp-{os.getpid()}")
    staging.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    staging.replace(path)
    return state


def read_cursor_availability(
    *,
    path: Path | None = None,
    environ: dict[str, str] | None = None,
) -> ProviderAvailabilityState | None:
    target = path or resolve_state_path(environ)
    if not target.is_file():
        return None
    payload = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"invalid availability state in {target}")
    return ProviderAvailabilityState(
        available=bool(payload.get("available")),
        reason=str(payload.get("reason", "")),
        timestamp=str(payload.get("timestamp", "")),
    )


def mark_cursor_available(
    *,
    reason: str = "cursor-api-proxy healthy",
    path: Path | None = None,
    environ: dict[str, str] | None = None,
) -> ProviderAvailabilityState:
    state = ProviderAvailabilityState(
        available=True,
        reason=reason,
        timestamp=_utc_timestamp(),
    )
    return _write_state(state, path or resolve_state_path(environ))


def mark_cursor_unavailable(
    *,
    reason: str,
    path: Path | None = None,
    environ: dict[str, str] | None = None,
) -> ProviderAvailabilityState:
    state = ProviderAvailabilityState(
        available=False,
        reason=reason,
        timestamp=_utc_timestamp(),
    )
    return _write_state(state, path or resolve_state_path(environ))
