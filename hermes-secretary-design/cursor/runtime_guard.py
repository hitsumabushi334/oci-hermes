"""Runtime Classification Guard for Cursor provider access.

Invoked immediately before Hermes generates a Cursor provider request. The guard is
pure and side-effect free: callers must skip adapter/provider HTTP when
``GuardDecision.allowed`` is false.

Breaks caught:
- RESTRICTED typed context reaching Cursor (must deny with zero upstream HTTP).
- Missing free-form user classification treated as PUBLIC instead of CONFIDENTIAL.
- Client ``X-Hermes-Data-Classification`` header relaxing typed CONFIDENTIAL to PUBLIC.
- Raw Cursor model IDs or unknown aliases bypassing profile policy.
- Implicit fallback to another provider when Cursor is denied.
- Cursor alias selected for a profile that does not list it in ``selectable_aliases``.
- Cursor provider calls while ``provider_availability`` reports unavailable.
"""

from __future__ import annotations

import importlib
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

MODEL_ALIAS_PATTERN = re.compile(r"^[a-z][a-z0-9-]*@[1-9][0-9]*$")
LEGACY_DYNAMIC_MODEL_ALIAS_PATTERN = re.compile(r"^cursor-model-[0-9a-f]{2,1024}@1$")
DYNAMIC_MODEL_ALIAS_PATTERN = re.compile(r"^cursor-model-[a-z0-9]+(?:-[a-z0-9]+)*@1$")
DYNAMIC_MODEL_ALIAS_TOKEN = "cursor-model-*"

CLASSIFICATIONS: tuple[str, ...] = ("PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED")
CLASSIFICATION_RANK: dict[str, int] = {name: index for index, name in enumerate(CLASSIFICATIONS)}

DEFAULT_MODELS_PATH = Path(__file__).resolve().parents[1] / "config" / "models.yml"
CURSOR_PROVIDER_ID = "cursor"
MISSING_USER_INPUT_FLOOR = "CONFIDENTIAL"

REASON_ALLOWED = "ALLOWED"
REASON_CLASSIFICATION_DENIED = "CLASSIFICATION_DENIED"
REASON_MODEL_NOT_FOUND = "MODEL_NOT_FOUND"
REASON_PROFILE_POLICY_DENIED = "PROFILE_POLICY_DENIED"
REASON_PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"


@dataclass(frozen=True)
class CursorAccessInput:
    """Inputs assembled by Hermes Core before Cursor provider request generation."""

    profile_id: str
    selected_model_alias: str
    context_classifications: Sequence[str] = ()
    attachment_classifications: Sequence[str] = ()
    shared_reference_classifications: Sequence[str] = ()
    user_input_classification: str | None = None
    claimed_data_classification: str | None = None


@dataclass(frozen=True)
class GuardDecision:
    """Result of runtime classification guard evaluation."""

    allowed: bool
    reason_code: str
    effective_classification: str
    selected_alias: str | None = None


@dataclass(frozen=True)
class ModelsPolicy:
    """Cursor alias and profile policy materialized from ``config/models.yml``."""

    cursor_aliases: Mapping[str, frozenset[str]]
    profile_selectable_aliases: Mapping[str, frozenset[str]]
    dynamic_cursor_models_enabled: bool = False
    dynamic_cursor_model_classifications: frozenset[str] = frozenset({"CONFIDENTIAL"})


def _normalize_classification(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip().upper()
    if normalized not in CLASSIFICATION_RANK:
        return None
    return normalized


def strictest_classification(*values: str | None) -> str | None:
    """Return the strictest known classification among ``values``."""

    ranked = [
        item
        for item in (_normalize_classification(value) for value in values)
        if item is not None
    ]
    if not ranked:
        return None
    return max(ranked, key=CLASSIFICATION_RANK.__getitem__)


def effective_classification(decision_input: CursorAccessInput) -> str:
    """Compute effective data classification for a Cursor access decision.

    Typed context, attachments, and shared references contribute directly.
    Missing free-form user input is floored to at least ``CONFIDENTIAL``.
    Optional header claims may only narrow (never relax) the typed result.
    """

    typed_sources = (
        *decision_input.context_classifications,
        *decision_input.attachment_classifications,
        *decision_input.shared_reference_classifications,
    )
    user_floor = (
        _normalize_classification(decision_input.user_input_classification)
        or MISSING_USER_INPUT_FLOOR
    )
    typed_effective = strictest_classification(*typed_sources, user_floor)
    assert typed_effective is not None

    header_claim = _normalize_classification(decision_input.claimed_data_classification)
    if header_claim is None:
        return typed_effective
    narrowed = strictest_classification(typed_effective, header_claim)
    assert narrowed is not None
    return narrowed


def load_models_policy(models_path: Path | str = DEFAULT_MODELS_PATH) -> ModelsPolicy:
    """Load Cursor alias allowlists and profile selectable aliases from models.yml."""

    path = Path(models_path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    aliases = raw.get("model_aliases", {})
    cursor_aliases: dict[str, frozenset[str]] = {}
    for alias, config in aliases.items():
        if not isinstance(config, Mapping) or config.get("provider_id") != CURSOR_PROVIDER_ID:
            continue
        allowed = config.get("allowed_classifications", [])
        cursor_aliases[str(alias)] = frozenset(str(item).upper() for item in allowed)

    profile_policies = raw.get("profile_model_policies", {})
    profile_selectable: dict[str, frozenset[str]] = {}
    for profile_id, policy in profile_policies.items():
        if not isinstance(policy, Mapping):
            continue
        selectable = policy.get("selectable_aliases", [])
        profile_selectable[str(profile_id)] = frozenset(str(item) for item in selectable)

    cursor_provider = raw.get("providers", {}).get(CURSOR_PROVIDER_ID, {})
    dynamic_enabled = bool(cursor_provider.get("dynamic_models", False)) if isinstance(cursor_provider, Mapping) else False
    dynamic_classes = frozenset(
        str(item).upper()
        for item in (cursor_provider.get("dynamic_model_classifications", ["CONFIDENTIAL"]) if isinstance(cursor_provider, Mapping) else ["CONFIDENTIAL"])
        if str(item).upper() in CLASSIFICATION_RANK and str(item).upper() != "RESTRICTED"
    ) or frozenset({"CONFIDENTIAL"})
    return ModelsPolicy(
        cursor_aliases=cursor_aliases,
        profile_selectable_aliases=profile_selectable,
        dynamic_cursor_models_enabled=dynamic_enabled,
        dynamic_cursor_model_classifications=dynamic_classes,
    )


@lru_cache(maxsize=4)
def _cached_models_policy(models_path: str) -> ModelsPolicy:
    return load_models_policy(models_path)


def _resolve_models_policy(models_policy: ModelsPolicy | Mapping[str, Any] | None) -> ModelsPolicy:
    if models_policy is None:
        return _cached_models_policy(str(DEFAULT_MODELS_PATH))
    if isinstance(models_policy, ModelsPolicy):
        return models_policy
    cursor_aliases = {
        str(alias): frozenset(str(item).upper() for item in allowed)
        for alias, allowed in models_policy.get("cursor_aliases", {}).items()
    }
    profile_selectable = {
        str(profile): frozenset(str(item) for item in aliases)
        for profile, aliases in models_policy.get("profile_selectable_aliases", {}).items()
    }
    dynamic_enabled = bool(models_policy.get("dynamic_cursor_models_enabled", False))
    dynamic_classes = frozenset(
        str(item).upper()
        for item in models_policy.get("dynamic_cursor_model_classifications", ["CONFIDENTIAL"])
        if str(item).upper() in CLASSIFICATION_RANK and str(item).upper() != "RESTRICTED"
    ) or frozenset({"CONFIDENTIAL"})
    return ModelsPolicy(
        cursor_aliases=cursor_aliases,
        profile_selectable_aliases=profile_selectable,
        dynamic_cursor_models_enabled=dynamic_enabled,
        dynamic_cursor_model_classifications=dynamic_classes,
    )


def _provider_available(provider_id: str = CURSOR_PROVIDER_ID) -> tuple[bool, str | None]:
    """Optional hook into ``cursor.provider_availability`` (owned by SupervisorRuntime).

    Tolerates ImportError or a missing state file during parallel rollout. When a
    state file exists and ``available`` is false, deny with ``PROVIDER_UNAVAILABLE``
    or the persisted ``reason`` string from SupervisorRuntime.
    """

    if provider_id != CURSOR_PROVIDER_ID:
        return True, None

    try:
        module = importlib.import_module("cursor.provider_availability")
    except ImportError:
        return True, None

    reader = getattr(module, "read_cursor_availability", None)
    if reader is None:
        return True, None

    try:
        state = reader()
    except Exception:
        return True, None

    if state is None:
        return True, None

    available = bool(getattr(state, "available", True))
    if available:
        return True, None

    reason = getattr(state, "reason", "") or REASON_PROVIDER_UNAVAILABLE
    return False, str(reason)


def evaluate_cursor_access(
    decision_input: CursorAccessInput | Mapping[str, Any],
    *,
    models_policy: ModelsPolicy | Mapping[str, Any] | None = None,
    provider_available: bool | None = None,
    provider_unavailable_reason: str | None = None,
) -> GuardDecision:
    """Evaluate whether Cursor provider HTTP may proceed for this turn.

    Hermes Core / AdapterCore should call this immediately before building the
    OpenAI request body. When ``allowed`` is false, emit the ``reason_code`` to
    the caller and perform zero Cursor adapter/provider HTTP calls.
    """

    if not isinstance(decision_input, CursorAccessInput):
        decision_input = CursorAccessInput(**dict(decision_input))

    alias = decision_input.selected_model_alias
    effective = effective_classification(decision_input)
    deny = lambda reason: GuardDecision(
        allowed=False,
        reason_code=reason,
        effective_classification=effective,
        selected_alias=None,
    )

    if provider_available is False:
        return deny(provider_unavailable_reason or REASON_PROVIDER_UNAVAILABLE)

    available, unavailable_reason = _provider_available()
    if provider_available is None and not available:
        return deny(unavailable_reason or REASON_PROVIDER_UNAVAILABLE)

    readable_dynamic = isinstance(alias, str) and DYNAMIC_MODEL_ALIAS_PATTERN.fullmatch(alias) is not None
    legacy_dynamic = isinstance(alias, str) and LEGACY_DYNAMIC_MODEL_ALIAS_PATTERN.fullmatch(alias) is not None
    if not isinstance(alias, str) or not (MODEL_ALIAS_PATTERN.fullmatch(alias) or readable_dynamic or legacy_dynamic):
        return deny(REASON_MODEL_NOT_FOUND)

    policy = _resolve_models_policy(models_policy)
    dynamic_alias = readable_dynamic or legacy_dynamic
    if dynamic_alias:
        if not policy.dynamic_cursor_models_enabled:
            return deny(REASON_MODEL_NOT_FOUND)
    elif alias not in policy.cursor_aliases:
        return deny(REASON_MODEL_NOT_FOUND)

    selectable = policy.profile_selectable_aliases.get(decision_input.profile_id)
    if selectable is None:
        return deny(REASON_PROFILE_POLICY_DENIED)
    if dynamic_alias:
        if DYNAMIC_MODEL_ALIAS_TOKEN not in selectable:
            return deny(REASON_PROFILE_POLICY_DENIED)
    elif alias not in selectable:
        return deny(REASON_PROFILE_POLICY_DENIED)

    if effective == "RESTRICTED":
        return deny(REASON_CLASSIFICATION_DENIED)

    allowed_for_alias = (
        policy.dynamic_cursor_model_classifications
        if dynamic_alias
        else policy.cursor_aliases[alias]
    )
    if effective not in allowed_for_alias:
        return deny(REASON_CLASSIFICATION_DENIED)

    return GuardDecision(
        allowed=True,
        reason_code=REASON_ALLOWED,
        effective_classification=effective,
        selected_alias=alias,
    )


def guard_cursor_provider_request(
    decision_input: CursorAccessInput | Mapping[str, Any],
    http_call: Any,
    /,
    **kwargs: Any,
) -> GuardDecision:
    """Evaluate the guard and invoke ``http_call`` only when access is allowed.

    ``http_call`` must be a zero-argument callable performing adapter/provider HTTP.
    Returns the guard decision either way; denied paths leave ``http_call`` untouched.
    """

    decision = evaluate_cursor_access(decision_input, **kwargs)
    if decision.allowed:
        http_call()
    return decision
