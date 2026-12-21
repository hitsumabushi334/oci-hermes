from __future__ import annotations

import logging
import math
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Protocol

from .client import ClassifierAnswer
from .config import RouterConfig, load_router_config

logger = logging.getLogger("oci_hermes.router")

# A hung classifier call cannot be interrupted, only abandoned.  All calls share
# one small pool, and a call is refused while every slot is still busy, so an
# unresponsive provider cannot grow threads or connections without bound.
_MAX_IN_FLIGHT = 2
_POOL = ThreadPoolExecutor(max_workers=_MAX_IN_FLIGHT, thread_name_prefix="route-classifier")
_SLOTS = threading.BoundedSemaphore(_MAX_IN_FLIGHT)
# Jev choice probabilities are one distribution over the candidates.  Accept
# rounding error only; anything further off is not a usable distribution.
_DISTRIBUTION_TOLERANCE = 0.02


@dataclass(frozen=True)
class RoutingDecision:
    target: str
    probability: float
    probabilities: dict[str, float]
    fallback: bool
    reason: str
    domain_change: float | None = None


class _Classifier(Protocol):
    def classify(
        self,
        *,
        state: str,
        candidates: Mapping[str, str],
        instructions: str,
    ) -> Mapping[str, float]: ...


def _build_state(
    message: str, conversation_context: str | None, supplement: str | None = None
) -> str:
    """Past turns and the current request in separate sections, never both in one."""
    context = conversation_context.strip() if isinstance(conversation_context, str) else ""
    if not context and not supplement:
        return str(message)
    sections = []
    if context:
        sections.append(f"Recent conversation:\n{context}")
    if supplement:
        sections.append(f"Prior dialog state (latest user request takes precedence):\n{supplement}")
    sections.append(f"Current user request:\n{message}")
    return "\n".join(sections)


def _unit_interval(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and 0.0 <= number <= 1.0 else None


def _valid_probabilities(raw: Any, candidates: Mapping[str, str]) -> dict[str, float]:
    """Return the choice distribution, or ``{}`` when it is not one."""
    if not isinstance(raw, Mapping) or not raw:
        return {}
    result: dict[str, float] = {}
    for key, value in raw.items():
        number = _unit_interval(value)
        if key not in candidates or number is None:
            return {}
        result[str(key)] = number
    if abs(sum(result.values()) - 1.0) > _DISTRIBUTION_TOLERANCE:
        return {}
    return result


def resolve_route(
    current_target: str | None,
    probabilities: Mapping[str, float],
    domain_change: float | None,
    cfg: RouterConfig,
) -> tuple[str, str]:
    """Sticky routing state machine; returns ``(target, reason)``.

    ``probabilities`` is one choice distribution, so a challenger at
    ``switch_threshold`` already outweighs the current agent; no margin test.
    """
    target, probability = max(probabilities.items(), key=lambda item: item[1])
    if current_target is None:
        if probability < cfg.initial_threshold:
            return cfg.entry_profile, "below_threshold"
        return target, "general_selected" if target == cfg.entry_profile else "confident"
    if target == current_target:
        return current_target, "sticky"
    if probability >= cfg.switch_threshold:
        return target, "switch"
    if (
        domain_change is not None
        and domain_change >= cfg.domain_change_threshold
        and probability >= cfg.domain_change_target_threshold
    ):
        return target, "domain_change"
    return current_target, "sticky"


def _fallback(
    cfg: RouterConfig,
    reason: str,
    *,
    current_target: str | None = None,
    probability: float = 0.0,
    probabilities: dict[str, float] | None = None,
) -> RoutingDecision:
    """Classifier failure: keep the current agent, or General when there is none."""
    logger.info("router_fallback reason=%s", reason)
    return RoutingDecision(
        target=current_target or cfg.entry_profile,
        probability=probability,
        probabilities=probabilities or {},
        fallback=True,
        reason=reason,
    )


def _classify(
    client: Any, state: str, cfg: RouterConfig, current_target: str | None, image_paths: tuple[Path, ...]
) -> ClassifierAnswer:
    domain_instructions = None
    if current_target is not None:
        domain_instructions = cfg.domain_change_instructions.format(
            current=current_target, description=cfg.candidates.get(current_target, "")
        )
    route = getattr(client, "classify_route", None)
    if callable(route):
        media = {"image_paths": image_paths} if image_paths else {}
        return route(
            state=state,
            candidates=cfg.candidates,
            instructions=cfg.instructions,
            domain_change_instructions=domain_instructions,
            **media,
        )
    # Choice-only classifiers: no domain-change signal, only the switch threshold.
    raw = client.classify(state=state, candidates=cfg.candidates, instructions=cfg.instructions)
    return ClassifierAnswer(probabilities=raw)


def decide(
    message: str,
    *,
    client: _Classifier,
    config: RouterConfig | None = None,
    conversation_context: str | None = None,
    current_target: str | None = None,
    supplement: str | None = None,
    image_paths: tuple[Path, ...] = (),
) -> RoutingDecision:
    """``conversation_context`` is the bounded past of the thread, without ``message``."""
    cfg = config or load_router_config()
    state = _build_state(message, conversation_context, supplement)

    if not _SLOTS.acquire(blocking=False):
        return _fallback(cfg, "busy", current_target=current_target)

    def _call() -> Any:
        try:
            return _classify(client, state, cfg, current_target, image_paths)
        finally:
            _SLOTS.release()

    try:
        future = _POOL.submit(_call)
    except Exception:
        _SLOTS.release()
        return _fallback(cfg, "classifier_error", current_target=current_target)
    try:
        answer = future.result(timeout=cfg.timeout_seconds)
    except FuturesTimeout:
        return _fallback(cfg, "timeout", current_target=current_target)
    except Exception:
        return _fallback(cfg, "classifier_error", current_target=current_target)

    raw = answer.probabilities if isinstance(answer, ClassifierAnswer) else answer
    probabilities = _valid_probabilities(raw, cfg.candidates)
    if not probabilities:
        return _fallback(cfg, "invalid_response", current_target=current_target)
    domain_change = (
        _unit_interval(answer.domain_change) if isinstance(answer, ClassifierAnswer) else None
    )

    target, reason = resolve_route(current_target, probabilities, domain_change, cfg)
    return RoutingDecision(
        target=target,
        probability=probabilities.get(target, 0.0),
        probabilities=probabilities,
        fallback=reason == "below_threshold",
        reason=reason,
        domain_change=domain_change,
    )
