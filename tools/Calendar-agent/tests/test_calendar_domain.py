from __future__ import annotations

import importlib
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).parents[3]
AGENT_ROOT = REPO_ROOT / "tools" / "Calendar-agent"


def _load_domain_modules() -> tuple[object, object, object]:
    paths = (
        AGENT_ROOT / "calendar_adapter" / "fake.py",
        AGENT_ROOT / "calendar_tool" / "models.py",
        AGENT_ROOT / "calendar_tool" / "service.py",
    )
    for path in paths:
        assert path.is_file(), f"Calendar Agent source is missing: {path}"
    sys.path.insert(0, str(AGENT_ROOT))
    return (
        importlib.import_module("calendar_adapter.fake"),
        importlib.import_module("calendar_tool.models"),
        importlib.import_module("calendar_tool.service"),
    )


def _service(service_module: object, fake_module: object):
    from shared_reference.repository import ReferenceRepository

    provider = fake_module.FakeCalendarProvider()
    repository = ReferenceRepository(":memory:")
    return service_module.CalendarService(
        provider=provider, references=repository
    ), provider


def test_ambiguous_list_returns_candidates_without_mutation() -> None:
    fake_module, _models, service_module = _load_domain_modules()
    service, provider = _service(service_module, fake_module)
    provider.seed_event(
        owner_user_id="user-1",
        calendar_id="primary",
        summary="定例会議",
        start_at=datetime(2026, 8, 3, 10, tzinfo=UTC),
        end_at=datetime(2026, 8, 3, 11, tzinfo=UTC),
    )

    result = service.list_events(owner_user_id="user-1", query="定例")

    assert len(result.items) == 1
    assert result.items[0].summary == "定例会議"
    assert provider.create_calls == 0
    assert provider.update_calls == 0
    assert provider.delete_calls == 0


def test_create_is_idempotent_and_commits_reference_once() -> None:
    fake_module, models, service_module = _load_domain_modules()
    service, provider = _service(service_module, fake_module)
    draft = models.EventDraft(
        owner_user_id="user-1",
        source_profile_id="calendar",
        calendar_id="primary",
        summary="設計レビュー",
        start_at=datetime(2026, 8, 4, 10, tzinfo=UTC),
        end_at=datetime(2026, 8, 4, 11, tzinfo=UTC),
        timezone="Asia/Tokyo",
    )

    first = service.create_event(draft, operation_id="op-create-1")
    second = service.create_event(draft, operation_id="op-create-1")

    assert first == second
    assert first.status == "completed"
    assert provider.create_calls == 1


def test_provider_uncertainty_is_not_reported_as_success() -> None:
    fake_module, models, service_module = _load_domain_modules()
    service, provider = _service(service_module, fake_module)
    provider.fail_next_create_with_unknown_outcome = True
    draft = models.EventDraft(
        owner_user_id="user-1",
        source_profile_id="calendar",
        calendar_id="primary",
        summary="外部連携確認",
        start_at=datetime(2026, 8, 5, 10, tzinfo=UTC),
        end_at=datetime(2026, 8, 5, 11, tzinfo=UTC),
        timezone="Asia/Tokyo",
    )

    result = service.create_event(draft, operation_id="op-unknown-1")

    assert result.status == "reconciliation_required"
    assert result.summary_ja != "作成しました"
def test_completed_create_keeps_create_operation_type_and_identity_fields() -> None:
    fake_module, models, service_module = _load_domain_modules()
    service, _provider = _service(service_module, fake_module)
    draft = models.EventDraft(
        owner_user_id="user-1",
        source_profile_id="calendar",
        calendar_id="primary",
        summary="作成操作種別",
        start_at=datetime(2026, 8, 6, 10, tzinfo=UTC),
        end_at=datetime(2026, 8, 6, 11, tzinfo=UTC),
        timezone="Asia/Tokyo",
    )

    result = service.create_event(draft, operation_id="op-create-type")

    record = service.references.get_operation("op-create-type")
    assert result.status == "completed"
    assert record is not None
    assert record.operation_type == "create"
    assert record.reference_id == result.reference_id
    assert record.external_event_id == result.external_event_id


def test_recent_resolution_filters_create_and_update_operation_history() -> None:
    fake_module, models, service_module = _load_domain_modules()
    service, _provider = _service(service_module, fake_module)
    draft = models.EventDraft(
        owner_user_id="user-1",
        source_profile_id="calendar",
        calendar_id="primary",
        summary="作成した予定",
        start_at=datetime(2026, 8, 7, 10, tzinfo=UTC),
        end_at=datetime(2026, 8, 7, 11, tzinfo=UTC),
        timezone="Asia/Tokyo",
    )
    created = service.create_event(draft, operation_id="op-create-recent")
    updated = service.update_event(
        owner_user_id="user-1",
        reference_id=str(created.reference_id),
        patch=models.EventPatch(summary="更新した予定"),
        operation_id="op-update-recent",
    )

    create_match = service.resolve_reference(
        owner_user_id="user-1", relation="recent", operation_type="create"
    )
    update_match = service.resolve_reference(
        owner_user_id="user-1", relation="recent", operation_type="update"
    )

    create_record = service.references.get_operation("op-create-recent")
    update_record = service.references.get_operation("op-update-recent")
    assert create_record is not None and create_record.operation_type == "create"
    assert update_record is not None and update_record.operation_type == "update"
    assert create_match.status == "completed"
    assert create_match.reference_id == created.reference_id
    assert update_match.status == "completed"
    assert update_match.reference_id == updated.reference_id


def test_resolve_reference_prefers_explicit_reference_and_clarifies_ambiguity() -> None:
    fake_module, models, service_module = _load_domain_modules()
    service, _provider = _service(service_module, fake_module)
    for index in range(2):
        service.create_event(
            models.EventDraft(
                owner_user_id="user-1",
                source_profile_id="calendar",
                calendar_id="primary",
                summary="重複タイトル",
                start_at=datetime(2026, 8, 8 + index, 10, tzinfo=UTC),
                end_at=datetime(2026, 8, 8 + index, 11, tzinfo=UTC),
                timezone="Asia/Tokyo",
            ),
            operation_id=f"op-duplicate-{index}",
        )

    explicit = service.resolve_reference(
        owner_user_id="user-1",
        relation="recent",
        operation_type="read",
        reference_id="calendar-ref-fake-event-1",
    )
    ambiguous = service.resolve_reference(
        owner_user_id="user-1", relation="recent", operation_type="read"
    )

    assert explicit.status == "completed"
    assert explicit.reference_id == "calendar-ref-fake-event-1"
    assert ambiguous.status == "clarify"
    assert len(ambiguous.items) == 2
