from __future__ import annotations

import logging
import math
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence

from .config import RouterConfig, load_router_config

logger = logging.getLogger("oci_hermes.router")

# A hung classifier call cannot be interrupted, only abandoned.  All calls share
# one small pool, and a call is refused while every slot is still busy, so an
# unresponsive Jev endpoint cannot grow threads or connections without bound.
_MAX_IN_FLIGHT = 2
_POOL = ThreadPoolExecutor(max_workers=_MAX_IN_FLIGHT, thread_name_prefix="jev-router")
_SLOTS = threading.BoundedSemaphore(_MAX_IN_FLIGHT)


@dataclass(frozen=True)
class RoutingDecision:
    target: str
    probability: float
    probabilities: dict[str, float]
    fallback: bool
    reason: str


class _Classifier(Protocol):
    def classify(
        self,
        *,
        state: str,
        candidates: Mapping[str, str],
        instructions: str,
    ) -> Mapping[str, float]: ...


def _build_state(message: str, history: Sequence[str] | None, *, limit: int) -> str:
    parts: list[str] = []
    if history and limit > 0:
        parts.extend(str(item) for item in list(history)[-limit:] if str(item).strip())
    parts.append(str(message))
    return "\n".join(parts)


def _valid_probabilities(raw: Any, candidates: Mapping[str, str]) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        return {}
    result: dict[str, float] = {}
    for key, value in raw.items():
        if key not in candidates or isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and 0.0 <= number <= 1.0:
            result[str(key)] = number
    return result


def _fallback(
    cfg: RouterConfig,
    reason: str,
    *,
    probability: float = 0.0,
    probabilities: dict[str, float] | None = None,
) -> RoutingDecision:
    logger.info("router_fallback reason=%s", reason)
    return RoutingDecision(
        target=cfg.entry_profile,
        probability=probability,
        probabilities=probabilities or {},
        fallback=True,
        reason=reason,
    )


def decide(
    message: str,
    *,
    client: _Classifier,
    config: RouterConfig | None = None,
    history: Sequence[str] | None = None,
) -> RoutingDecision:
    cfg = config or load_router_config()
    state = _build_state(message, history, limit=cfg.history_messages)

    if not _SLOTS.acquire(blocking=False):
        return _fallback(cfg, "busy")

    def _call() -> Any:
        try:
            return client.classify(
                state=state,
                candidates=cfg.candidates,
                instructions=cfg.instructions,
            )
        finally:
            _SLOTS.release()

    try:
        future = _POOL.submit(_call)
    except Exception:
        _SLOTS.release()
        return _fallback(cfg, "classifier_error")
    try:
        raw = future.result(timeout=cfg.timeout_seconds)
    except FuturesTimeout:
        return _fallback(cfg, "timeout")
    except Exception:
        return _fallback(cfg, "classifier_error")

    probabilities = _valid_probabilities(raw, cfg.candidates)
    if not probabilities:
        return _fallback(cfg, "invalid_response")

    target, probability = max(probabilities.items(), key=lambda item: item[1])
    if probability < cfg.threshold:
        return _fallback(
            cfg, "below_threshold", probability=probability, probabilities=probabilities
        )
    if target == cfg.entry_profile:
        return RoutingDecision(
            target=cfg.entry_profile,
            probability=probability,
            probabilities=probabilities,
            fallback=False,
            reason="general_selected",
        )
    return RoutingDecision(
        target=target,
        probability=probability,
        probabilities=probabilities,
        fallback=False,
        reason="confident",
    )
