from __future__ import annotations

from datetime import UTC, datetime

from calendar_adapter.protocol import (
    CalendarProvider,
    ExternalCalendarEvent,
    ProviderOutcomeUnknown,
)
from shared_reference.models import EventReference
from shared_reference.repository import ReferenceRepository

from .models import CalendarCandidate, EventDraft, EventPatch, ToolResult


class CalendarService:
    """Composite Calendar tool service.

    Each write owns both provider coordination and local reference persistence.
    Callers never need to issue a raw calendar mutation and a raw DB mutation as
    separate model actions.
    """

    def __init__(
        self, *, provider: CalendarProvider, references: ReferenceRepository
    ) -> None:
        self.provider = provider
        self.references = references

    def list_events(
        self,
        *,
        owner_user_id: str,
        query: str | None = None,
        calendar_id: str | None = None,
        page_size: int = 50,
        page_token: str | None = None,
        now: datetime | None = None,
    ) -> ToolResult:
        current = now or datetime.now(UTC)
        self.references.purge_expired(now=current)
        page = self.references.list_event_candidates(
            owner_user_id=owner_user_id,
            source_profile_id="calendar",
            query=query,
            page_size=page_size,
            page_token=page_token,
            now=current,
        )
        candidates_by_event_id: dict[str, CalendarCandidate] = {}
        warnings: list[str] = []
        for reference in page.items:
            latest = self.provider.get_event(
                owner_user_id=owner_user_id,
                calendar_id=reference.external_calendar_id,
                event_id=reference.external_event_id,
            )
            if latest is not None:
                candidates_by_event_id[latest.event_id] = self._candidate(
                    latest, reference_id=reference.reference_id
                )
            else:
                candidates_by_event_id[reference.external_event_id] = (
                    self._candidate_from_reference(reference)
                )
                warnings.append("external_state_not_found_for_reference")
        for event in self.provider.list_events(
            owner_user_id=owner_user_id, calendar_id=calendar_id, query=query
        ):
            reference = self.references.get_by_external_event_id(event.event_id)
            if reference is not None and not self.references.is_reference_visible(
                reference, current
            ):
                continue
            candidates_by_event_id.setdefault(
                event.event_id,
                self._candidate(
                    event, reference_id=reference.reference_id if reference else None
                ),
            )
        candidates = tuple(
            sorted(
                candidates_by_event_id.values(),
                key=lambda candidate: (candidate.start_at, candidate.external_event_id),
            )[: max(1, min(page_size, 100))]
        )
        return ToolResult(
            status="completed",
            summary_ja=f"候補を{len(candidates)}件取得しました。",
            items=candidates,
            next_page_token=page.next_page_token,
            warnings=tuple(sorted(set(warnings))),
        )

    def get_event(
        self,
        *,
        owner_user_id: str,
        reference_id: str | None = None,
        external_event_id: str | None = None,
    ) -> ToolResult:
        reference = (
            self.references.get_event_reference(
                reference_id, owner_user_id=owner_user_id
            )
            if reference_id
            else None
        )
        event_id = external_event_id or (
            reference.external_event_id if reference else None
        )
        calendar_id = reference.external_calendar_id if reference else "primary"
        if not event_id:
            return ToolResult(status="error", summary_ja="予定を特定できません。")
        event = self.provider.get_event(
            owner_user_id=owner_user_id, calendar_id=calendar_id, event_id=event_id
        )
        if event is None:
            return ToolResult(
                status="error", summary_ja="外部カレンダー上の予定が見つかりません。"
            )
        return ToolResult(
            status="completed",
            summary_ja="最新の予定を取得しました。",
            reference_id=reference.reference_id if reference else None,
            external_event_id=event.event_id,
            items=(
                self._candidate(
                    event, reference_id=reference.reference_id if reference else None
                ),
            ),
        )
    def resolve_reference(
        self,
        *,
        owner_user_id: str,
        relation: str = "recent",
        operation_type: str | None = None,
        reference_id: str | None = None,
        query: str | None = None,
        calendar_id: str | None = None,
        page_size: int = 5,
    ) -> ToolResult:
        if relation not in {"recent", "latest", "last"}:
            raise ValueError("unsupported reference relation")
        limit = max(1, min(int(page_size), 5))

        if reference_id:
            reference = self.references.get_event_reference(
                reference_id, owner_user_id=owner_user_id
            )
            if reference is None:
                return ToolResult(
                    status="error",
                    summary_ja="指定された検索用参照が見つかりません。",
                )
            return ToolResult(
                status="completed",
                summary_ja="指定された検索用参照を解決しました。",
                reference_id=reference.reference_id,
                external_event_id=reference.external_event_id,
                items=(self._candidate_from_reference(reference),),
            )

        normalized_type = operation_type.casefold() if operation_type else None
        operations = self.references.list_operations(
            relation=relation,
            operation_type=normalized_type,
            owner_user_id=owner_user_id,
            source_profile_id="calendar",
            limit=max(limit, 5),
        )
        operation_candidates: list[CalendarCandidate] = []
        seen_reference_ids: set[str] = set()
        for operation in operations:
            candidate_id = operation.reference_id
            if not candidate_id:
                result = self.references.decode_operation_result(operation) or {}
                candidate_id = result.get("reference_id")
            if not isinstance(candidate_id, str) or candidate_id in seen_reference_ids:
                continue
            reference = self.references.get_event_reference(
                candidate_id, owner_user_id=owner_user_id
            )
            if reference is None:
                continue
            seen_reference_ids.add(candidate_id)
            operation_candidates.append(self._candidate_from_reference(reference))
        if operation_candidates:
            if len(operation_candidates) == 1:
                candidate = operation_candidates[0]
                return ToolResult(
                    status="completed",
                    summary_ja="最近の予定を解決しました。",
                    reference_id=candidate.reference_id,
                    external_event_id=candidate.external_event_id,
                    items=(candidate,),
                )
            return ToolResult(
                status="clarify",
                summary_ja="最近の予定候補が複数あるため、対象を指定してください。",
                items=tuple(operation_candidates[:limit]),
            )

        page = self.references.list_event_candidates(
            owner_user_id=owner_user_id,
            source_profile_id="calendar",
            query=query,
            page_size=limit,
            page_token=None,
        )
        for reference in page.items:
            self.references.touch_reference(reference.reference_id)
        local_candidates = tuple(
            self._candidate_from_reference(reference) for reference in page.items
        )
        if local_candidates:
            if len(local_candidates) == 1:
                candidate = local_candidates[0]
                return ToolResult(
                    status="completed",
                    summary_ja="検索用参照から予定を解決しました。",
                    reference_id=candidate.reference_id,
                    external_event_id=candidate.external_event_id,
                    items=(candidate,),
                )
            return ToolResult(
                status="clarify",
                summary_ja="予定候補が複数あるため、対象を指定してください。",
                items=local_candidates[:limit],
            )

        provider_events = self.provider.list_events(
            owner_user_id=owner_user_id, calendar_id=calendar_id, query=query
        )
        provider_candidates: list[CalendarCandidate] = []
        for event in provider_events[:limit]:
            reference = self.references.get_by_external_event_id(event.event_id)
            if reference is not None and reference.owner_user_id != owner_user_id:
                continue
            provider_candidates.append(
                self._candidate(
                    event, reference_id=reference.reference_id if reference else None
                )
            )
        if len(provider_candidates) == 1:
            candidate = provider_candidates[0]
            return ToolResult(
                status="completed",
                summary_ja="外部カレンダーから予定を解決しました。",
                reference_id=candidate.reference_id,
                external_event_id=candidate.external_event_id,
                items=(candidate,),
            )
        if provider_candidates:
            return ToolResult(
                status="clarify",
                summary_ja="外部カレンダーの候補が複数あるため、対象を指定してください。",
                items=tuple(provider_candidates[:limit]),
            )
        return ToolResult(status="error", summary_ja="予定を特定できません。")

    def create_event(self, draft: EventDraft, *, operation_id: str) -> ToolResult:
        previous = self.references.get_operation(operation_id)
        if previous is not None and previous.result_json:
            return ToolResult.from_dict(
                self.references.decode_operation_result(previous) or {}
            )
        self.references.save_operation(
            operation_id=operation_id, operation_type="create", status="started"
        )
        try:
            external = self.provider.create_event(draft)
        except ProviderOutcomeUnknown:
            result = ToolResult(
                status="reconciliation_required",
                summary_ja="外部カレンダーの結果を確認できないため、作成完了とは報告しません。",
                operation_id=operation_id,
                warnings=("provider_outcome_unknown",),
            )
            self._save_result(
                operation_id,
                "create",
                "reconciliation_required",
                result,
                "provider_outcome_unknown",
            )
            return result
        except Exception as exc:  # noqa: BLE001 - provider boundary must map unexpected failures to retryable
            result = ToolResult(
                status="retryable",
                summary_ja="外部カレンダーへの登録に失敗しました。再試行可能です。",
                operation_id=operation_id,
                warnings=(type(exc).__name__,),
            )
            self._save_result(
                operation_id, "create", "retryable", result, type(exc).__name__
            )
            return result

        reference = self._reference_from_external(draft, external)
        self.references.upsert_event_reference(reference)
        result = ToolResult(
            status="completed",
            summary_ja="予定を登録し、検索用参照を更新しました。",
            operation_id=operation_id,
            reference_id=reference.reference_id,
            external_event_id=external.event_id,
        )
        self._save_result(operation_id, "create", "completed", result)
        return result

    def update_event(
        self,
        *,
        owner_user_id: str,
        reference_id: str,
        patch: EventPatch,
        operation_id: str,
    ) -> ToolResult:
        previous = self.references.get_operation(operation_id)
        if previous is not None and previous.result_json:
            return ToolResult.from_dict(
                self.references.decode_operation_result(previous) or {}
            )
        reference = self.references.get_event_reference(
            reference_id, owner_user_id=owner_user_id
        )
        if reference is None:
            return ToolResult(
                status="error",
                summary_ja="検索用参照が見つかりません。",
                operation_id=operation_id,
            )
        self.references.save_operation(
            operation_id=operation_id,
            operation_type="update",
            status="started",
            reference_id=reference.reference_id,
            external_event_id=reference.external_event_id,
        )
        latest = self.provider.get_event(
            owner_user_id=owner_user_id,
            calendar_id=reference.external_calendar_id,
            event_id=reference.external_event_id,
        )
        if latest is None:
            result = ToolResult(
                status="error",
                summary_ja="外部カレンダー上の最新予定が見つかりません。",
                operation_id=operation_id,
                reference_id=reference.reference_id,
                external_event_id=reference.external_event_id,
            )
            self._save_result(
                operation_id, "update", "error", result, "external_event_not_found"
            )
            return result
        try:
            updated = self.provider.update_event(latest, patch)
        except ProviderOutcomeUnknown:
            result = ToolResult(
                status="reconciliation_required",
                summary_ja="更新結果を確認できないため、完了とは報告しません。",
                operation_id=operation_id,
                reference_id=reference.reference_id,
                external_event_id=reference.external_event_id,
            )
            self._save_result(
                operation_id,
                "update",
                "reconciliation_required",
                result,
                "provider_outcome_unknown",
            )
            return result
        new_reference = self._reference_from_external(
            EventDraft(
                owner_user_id=reference.owner_user_id,
                source_profile_id=reference.source_profile_id,
                calendar_id=reference.external_calendar_id,
                summary=updated.summary,
                start_at=updated.start_at,
                end_at=updated.end_at,
                timezone=updated.timezone,
                recurring_parent_id=updated.recurring_parent_id,
                has_future_occurrences=updated.has_future_occurrences,
                is_all_day=updated.is_all_day,
            ),
            updated,
            reference_id=reference.reference_id,
        )
        self.references.upsert_event_reference(new_reference)
        result = ToolResult(
            status="completed",
            summary_ja="予定を更新し、検索用参照を同期しました。",
            operation_id=operation_id,
            reference_id=reference_id,
            external_event_id=updated.event_id,
        )
        self._save_result(operation_id, "update", "completed", result)
        return result

    def delete_event(
        self, *, owner_user_id: str, reference_id: str, operation_id: str
    ) -> ToolResult:
        previous = self.references.get_operation(operation_id)
        if previous is not None and previous.result_json:
            return ToolResult.from_dict(
                self.references.decode_operation_result(previous) or {}
            )
        reference = self.references.get_event_reference(
            reference_id, owner_user_id=owner_user_id
        )
        if reference is None:
            return ToolResult(
                status="error",
                summary_ja="検索用参照が見つかりません。",
                operation_id=operation_id,
            )
        self.references.save_operation(
            operation_id=operation_id,
            operation_type="delete",
            status="started",
            reference_id=reference.reference_id,
            external_event_id=reference.external_event_id,
        )
        latest = self.provider.get_event(
            owner_user_id=owner_user_id,
            calendar_id=reference.external_calendar_id,
            event_id=reference.external_event_id,
        )
        if latest is None:
            self.references.delete_event_reference(
                reference_id, reason="external_event_missing"
            )
            result = ToolResult(
                status="completed",
                summary_ja="外部カレンダーに存在しないため、検索用参照を整理しました。",
                operation_id=operation_id,
                reference_id=reference_id,
                external_event_id=reference.external_event_id,
            )
            self._save_result(operation_id, "delete", "completed", result)
            return result
        try:
            self.provider.delete_event(latest)
        except ProviderOutcomeUnknown:
            result = ToolResult(
                status="reconciliation_required",
                summary_ja="削除結果を確認できないため、完了とは報告しません。",
                operation_id=operation_id,
                reference_id=reference.reference_id,
                external_event_id=reference.external_event_id,
            )
            self._save_result(
                operation_id,
                "delete",
                "reconciliation_required",
                result,
                "provider_outcome_unknown",
            )
            return result
        self.references.delete_event_reference(reference_id)
        result = ToolResult(
            status="completed",
            summary_ja="予定を削除し、検索用参照を整理しました。",
            operation_id=operation_id,
            reference_id=reference_id,
            external_event_id=reference.external_event_id,
        )
        self._save_result(operation_id, "delete", "completed", result)
        return result

    def _save_result(
        self,
        operation_id: str,
        operation_type: str,
        status: str,
        result: ToolResult,
        error_code: str | None = None,
    ) -> None:
        self.references.save_operation(
            operation_id=operation_id,
            operation_type=operation_type,
            status=status,
            result=result.to_dict(),
            error_code=error_code,
            reference_id=result.reference_id,
            external_event_id=result.external_event_id,
        )

    @staticmethod
    def _candidate(
        event: ExternalCalendarEvent, *, reference_id: str | None
    ) -> CalendarCandidate:
        return CalendarCandidate(
            reference_id=reference_id,
            external_event_id=event.event_id,
            calendar_id=event.calendar_id,
            summary=event.summary,
            start_at=event.start_at,
            end_at=event.end_at,
            timezone=event.timezone,
            recurring_parent_id=event.recurring_parent_id,
            has_future_occurrences=event.has_future_occurrences,
            is_all_day=event.is_all_day,
            location=event.location,
            attendees=event.attendees,
            description=event.description,
        )

    @staticmethod
    def _candidate_from_reference(reference: EventReference) -> CalendarCandidate:
        return CalendarCandidate(
            reference_id=reference.reference_id,
            external_event_id=reference.external_event_id,
            calendar_id=reference.external_calendar_id,
            summary=reference.display_label,
            start_at=reference.start_at,
            end_at=reference.end_at,
            timezone=reference.timezone,
            recurring_parent_id=reference.recurring_parent_id,
            has_future_occurrences=reference.has_future_occurrences,
            is_all_day=reference.is_all_day,
        )

    @staticmethod
    def _reference_from_external(
        draft: EventDraft,
        event: ExternalCalendarEvent,
        *,
        reference_id: str | None = None,
    ) -> EventReference:
        return EventReference(
            reference_id=reference_id or f"calendar-ref-{event.event_id}",
            owner_user_id=draft.owner_user_id,
            source_profile_id=draft.source_profile_id,
            external_calendar_id=event.calendar_id,
            external_event_id=event.event_id,
            display_label=event.summary,
            start_at=event.start_at,
            end_at=event.end_at,
            timezone=event.timezone,
            recurring_parent_id=event.recurring_parent_id,
            has_future_occurrences=event.has_future_occurrences,
            is_all_day=event.is_all_day,
        )
