from __future__ import annotations

import importlib
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).parents[3]
AGENT_ROOT = REPO_ROOT / "tools" / "Calendar-agent"


def _load_agent_modules() -> tuple[object, object, object]:
    repository_path = AGENT_ROOT / "shared_reference" / "repository.py"
    models_path = AGENT_ROOT / "shared_reference" / "models.py"
    retention_path = AGENT_ROOT / "jobs" / "retention.py"
    for path in (repository_path, models_path, retention_path):
        assert path.is_file(), f"Calendar Agent source is missing: {path}"
    sys.path.insert(0, str(AGENT_ROOT))
    return (
        importlib.import_module("shared_reference.repository"),
        importlib.import_module("shared_reference.models"),
        importlib.import_module("jobs.retention"),
    )


def _reference(
    models: object,
    *,
    reference_id: str,
    label: str,
    end_at: datetime,
    recurring: bool = False,
):
    return models.EventReference(
        reference_id=reference_id,
        owner_user_id="user-1",
        source_profile_id="calendar",
        external_calendar_id="primary",
        external_event_id=f"event-{reference_id}",
        display_label=label,
        start_at=end_at - timedelta(hours=1),
        end_at=end_at,
        timezone="Asia/Tokyo",
        recurring_parent_id="parent-1" if recurring else None,
        has_future_occurrences=recurring,
    )


def test_list_candidates_is_scoped_paginated_and_excludes_expired_rows() -> None:
    repository_module, models, _ = _load_agent_modules()
    repository = repository_module.ReferenceRepository(":memory:")
    now = datetime(2026, 8, 1, 12, tzinfo=UTC)

    repository.upsert_event_reference(
        _reference(
            models,
            reference_id="ref-1",
            label="研究室ミーティング",
            end_at=now + timedelta(days=1),
        )
    )
    repository.upsert_event_reference(
        _reference(
            models,
            reference_id="ref-2",
            label="研究室ミーティング",
            end_at=now + timedelta(days=2),
        )
    )
    expired = _reference(
        models,
        reference_id="ref-old",
        label="研究室ミーティング",
        end_at=now - timedelta(days=3),
    )
    repository.upsert_event_reference(expired)

    page = repository.list_event_candidates(
        owner_user_id="user-1",
        source_profile_id="calendar",
        query="研究室",
        page_size=1,
        page_token=None,
        now=now,
    )

    assert [candidate.reference_id for candidate in page.items] == ["ref-1"]
    assert page.next_page_token
    assert all(candidate.reference_id != "ref-old" for candidate in page.items)


def test_retention_calculates_end_plus_two_local_calendar_days() -> None:
    _, models, retention_module = _load_agent_modules()
    end_at = datetime(2026, 8, 1, 23, 30, tzinfo=timezone(timedelta(hours=9)))

    reference = _reference(
        models, reference_id="ref-1", label="終日ではない予定", end_at=end_at
    )

    assert retention_module.calculate_purge_at(reference) == datetime(
        2026, 8, 3, 23, 30, tzinfo=timezone(timedelta(hours=9))
    )


def test_retention_keeps_recurring_parent_with_future_occurrences() -> None:
    repository_module, models, retention_module = _load_agent_modules()
    repository = repository_module.ReferenceRepository(":memory:")
    now = datetime(2026, 8, 10, 12, tzinfo=UTC)
    parent = _reference(
        models,
        reference_id="parent-1",
        label="毎週定例",
        end_at=now - timedelta(days=10),
        recurring=True,
    )
    repository.upsert_event_reference(parent)

    removed = retention_module.purge_expired(repository, now=now)

    assert removed == 0
    assert repository.get_event_reference("parent-1") is not None
