from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from .base import DomainReference, ReferenceResolution
from .operation import list_operations
from .sqlite import SQLiteReferenceStore, ensure_store


def _target(store: Any) -> tuple[Any, bool]:
    if isinstance(store, SQLiteReferenceStore) or hasattr(store, "get_reference"):
        return store, False
    return ensure_store(store), True


def get_reference(
    store: SQLiteReferenceStore | str | Path | Any,
    reference_id: str,
    *,
    owner_user_id: str | None = None,
    touch: bool = True,
) -> Any | None:
    target, owns_target = _target(store)
    try:
        if hasattr(target, "get_reference"):
            try:
                return target.get_reference(
                    reference_id, owner_user_id=owner_user_id, touch=touch
                )
            except TypeError:
                value = target.get_reference(reference_id)
                if value is not None and owner_user_id is not None:
                    if getattr(value, "owner_user_id", None) != owner_user_id:
                        return None
                if value is not None and touch and hasattr(target, "touch_reference"):
                    target.touch_reference(reference_id)
                return value
        raise TypeError("store does not implement reference lookup")
    finally:
        if owns_target:
            target.close()


def touch_reference(
    store: SQLiteReferenceStore | str | Path | Any,
    reference_id: str,
    *,
    at: datetime | None = None,
) -> bool:
    target, owns_target = _target(store)
    try:
        if not hasattr(target, "touch_reference"):
            raise TypeError("store does not implement reference access tracking")
        return bool(target.touch_reference(reference_id, at=at))
    finally:
        if owns_target:
            target.close()


def list_candidates(
    store: SQLiteReferenceStore | str | Path | Any,
    *,
    owner_user_id: str | None = None,
    source_profile_id: str | None = None,
    resource_type: str | None = None,
    query: str | None = None,
    relation: str = "recent",
    limit: int = 50,
) -> tuple[Any, ...]:
    target, owns_target = _target(store)
    try:
        if hasattr(target, "list_candidates"):
            try:
                return tuple(
                    target.list_candidates(
                        owner_user_id=owner_user_id,
                        source_profile_id=source_profile_id,
                        resource_type=resource_type,
                        query=query,
                        relation=relation,
                        limit=limit,
                    )
                )
            except TypeError:
                pass
        if hasattr(target, "list_event_candidates"):
            if owner_user_id is None or source_profile_id is None:
                raise ValueError("owner_user_id and source_profile_id are required")
            page = target.list_event_candidates(
                owner_user_id=owner_user_id,
                source_profile_id=source_profile_id,
                query=query,
                page_size=limit,
                page_token=None,
            )
            return tuple(page.items)
        raise TypeError("store does not implement candidate lookup")
    finally:
        if owns_target:
            target.close()


def _deduplicate(candidates: Iterable[Any]) -> tuple[Any, ...]:
    result: list[Any] = []
    seen: set[str] = set()
    for candidate in candidates:
        reference_id = getattr(candidate, "reference_id", None)
        if not isinstance(reference_id, str) or reference_id in seen:
            continue
        seen.add(reference_id)
        result.append(candidate)
    return tuple(result)


def resolve_recent_reference(
    store: SQLiteReferenceStore | str | Path | Any | None = None,
    *,
    relation: str = "recent",
    operation_type: str | None = None,
    reference_id: str | None = None,
    owner_user_id: str | None = None,
    source_profile_id: str | None = None,
    resource_type: str | None = None,
    query: str | None = None,
    provider_search: Callable[[], Iterable[Any]] | None = None,
    limit: int = 5,
    database: SQLiteReferenceStore | str | Path | Any | None = None,
) -> ReferenceResolution:
    """Resolve a recent relation with operation, local, then provider precedence.

    A single candidate is returned as ``resolved``. Multiple candidates are never
    guessed: callers receive ``clarify`` with a bounded candidate list.
    """
    if relation not in {"recent", "latest", "last"}:
        raise ValueError("unsupported reference relation")
    target_input = store if store is not None else database
    if target_input is None:
        raise ValueError("a profile-local reference store is required")
    target, owns_target = _target(target_input)
    try:
        if reference_id:
            selected = get_reference(
                target,
                reference_id,
                owner_user_id=owner_user_id,
                touch=True,
            )
            if selected is None:
                return ReferenceResolution(
                    status="not_found", reason="reference_not_found"
                )
            return ReferenceResolution(status="resolved", selected=selected)

        normalized_type = operation_type.casefold() if operation_type else None
        operations = list_operations(
            target,
            relation=relation,
            operation_type=normalized_type,
            owner_user_id=owner_user_id,
            source_profile_id=source_profile_id,
            limit=max(limit, 5),
        )
        operation_candidates = []
        for operation in operations:
            candidate_id = operation.reference_id
            if not candidate_id and operation.result:
                candidate_id = operation.result.get("reference_id")
            if not isinstance(candidate_id, str):
                continue
            candidate = get_reference(
                target,
                candidate_id,
                owner_user_id=owner_user_id,
                touch=True,
            )
            if candidate is not None:
                operation_candidates.append(candidate)
        candidates = _deduplicate(operation_candidates)
        if candidates:
            if len(candidates) == 1:
                return ReferenceResolution(status="resolved", selected=candidates[0])
            return ReferenceResolution(
                status="clarify",
                candidates=candidates[: max(1, min(limit, 5))],
                reason="multiple_recent_references",
            )

        local_candidates = _deduplicate(
            list_candidates(
                target,
                owner_user_id=owner_user_id,
                source_profile_id=source_profile_id,
                resource_type=resource_type,
                query=query,
                relation=relation,
                limit=max(limit, 5),
            )
        )
        if local_candidates:
            refreshed_candidates: list[Any] = []
            for candidate in local_candidates:
                candidate_id = getattr(candidate, "reference_id", None)
                if isinstance(candidate_id, str):
                    touch_reference(target, candidate_id)
                    refreshed = get_reference(
                        target,
                        candidate_id,
                        owner_user_id=owner_user_id,
                        touch=False,
                    )
                    refreshed_candidates.append(refreshed or candidate)
                else:
                    refreshed_candidates.append(candidate)
            local_candidates = _deduplicate(refreshed_candidates)
            if len(local_candidates) == 1:
                return ReferenceResolution(
                    status="resolved", selected=local_candidates[0]
                )
            return ReferenceResolution(
                status="clarify",
                candidates=local_candidates[: max(1, min(limit, 5))],
                reason="multiple_local_references",
            )

        if provider_search is not None:
            provider_candidates = _deduplicate(provider_search())
            if len(provider_candidates) == 1:
                return ReferenceResolution(
                    status="resolved", selected=provider_candidates[0]
                )
            if provider_candidates:
                return ReferenceResolution(
                    status="clarify",
                    candidates=provider_candidates[: max(1, min(limit, 5))],
                    reason="multiple_provider_references",
                )
        return ReferenceResolution(status="not_found", reason="reference_not_found")
    finally:
        if owns_target:
            target.close()


resolve_reference = resolve_recent_reference

__all__ = [
    "get_reference",
    "list_candidates",
    "purge_expired",
    "resolve_recent_reference",
    "resolve_reference",
    "touch_reference",
]


def purge_expired(
    store: SQLiteReferenceStore | str | Path | Any, *, now: datetime | None = None
) -> int:
    target, owns_target = _target(store)
    try:
        if not hasattr(target, "purge_expired"):
            raise TypeError("store does not implement retention")
        return int(target.purge_expired(now=now))
    finally:
        if owns_target:
            target.close()
