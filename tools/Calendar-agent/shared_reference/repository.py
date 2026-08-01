from __future__ import annotations

import base64
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .models import EventReference, OperationRecord, ReferencePage


def _iso(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value.isoformat()


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("stored datetime must be timezone-aware")
    return parsed


class ReferenceRepository:
    """SQLite repository for searchable references and retryable operations.

    The database is intentionally local to the Calendar Agent. The calendar
    provider remains the source of truth for event contents and state.
    """

    def __init__(self, database_path: str | Path = ":memory:") -> None:
        self._connection = sqlite3.connect(str(database_path), check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._migrate()

    def close(self) -> None:
        self._connection.close()

    def _migrate(self) -> None:
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS event_references (
                reference_id TEXT PRIMARY KEY,
                owner_user_id TEXT NOT NULL,
                source_profile_id TEXT NOT NULL,
                external_calendar_id TEXT NOT NULL,
                external_event_id TEXT NOT NULL UNIQUE,
                display_label TEXT NOT NULL,
                start_at TEXT NOT NULL,
                end_at TEXT NOT NULL,
                timezone TEXT NOT NULL,
                recurring_parent_id TEXT,
                has_future_occurrences INTEGER NOT NULL DEFAULT 0,
                is_all_day INTEGER NOT NULL DEFAULT 0,
                purge_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_event_references_owner_label
                ON event_references(owner_user_id, source_profile_id, display_label);
            CREATE INDEX IF NOT EXISTS idx_event_references_purge_at
                ON event_references(purge_at);
            CREATE TABLE IF NOT EXISTS reference_tombstones (
                reference_id TEXT PRIMARY KEY,
                external_event_id TEXT NOT NULL,
                purged_at TEXT NOT NULL,
                reason TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS operations (
                operation_id TEXT PRIMARY KEY,
                operation_type TEXT NOT NULL,
                status TEXT NOT NULL,
                result_json TEXT,
                error_code TEXT,
                updated_at TEXT NOT NULL
            );
            """
        )
        self._connection.commit()

    def upsert_event_reference(self, reference: EventReference) -> None:
        from jobs.retention import calculate_purge_at

        now = datetime.now(UTC).isoformat()
        purge_at = _iso(calculate_purge_at(reference))
        self._connection.execute(
            """
            INSERT INTO event_references (
                reference_id, owner_user_id, source_profile_id,
                external_calendar_id, external_event_id, display_label,
                start_at, end_at, timezone, recurring_parent_id,
                has_future_occurrences, is_all_day, purge_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(reference_id) DO UPDATE SET
                owner_user_id=excluded.owner_user_id,
                source_profile_id=excluded.source_profile_id,
                external_calendar_id=excluded.external_calendar_id,
                external_event_id=excluded.external_event_id,
                display_label=excluded.display_label,
                start_at=excluded.start_at,
                end_at=excluded.end_at,
                timezone=excluded.timezone,
                recurring_parent_id=excluded.recurring_parent_id,
                has_future_occurrences=excluded.has_future_occurrences,
                is_all_day=excluded.is_all_day,
                purge_at=excluded.purge_at,
                updated_at=excluded.updated_at
            """,
            (
                reference.reference_id,
                reference.owner_user_id,
                reference.source_profile_id,
                reference.external_calendar_id,
                reference.external_event_id,
                reference.display_label,
                _iso(reference.start_at),
                _iso(reference.end_at),
                reference.timezone,
                reference.recurring_parent_id,
                int(reference.has_future_occurrences),
                int(reference.is_all_day),
                purge_at,
                now,
                now,
            ),
        )
        self._connection.commit()

    def get_event_reference(self, reference_id: str) -> EventReference | None:
        row = self._connection.execute(
            "SELECT * FROM event_references WHERE reference_id = ?", (reference_id,)
        ).fetchone()
        return self._row_to_reference(row) if row else None

    def get_by_external_event_id(self, external_event_id: str) -> EventReference | None:
        row = self._connection.execute(
            "SELECT * FROM event_references WHERE external_event_id = ?",
            (external_event_id,),
        ).fetchone()
        return self._row_to_reference(row) if row else None

    def list_event_candidates(
        self,
        *,
        owner_user_id: str,
        source_profile_id: str,
        query: str | None,
        page_size: int = 50,
        page_token: str | None = None,
        now: datetime | None = None,
    ) -> ReferencePage[EventReference]:
        current = now or datetime.now(UTC)
        offset = self._decode_page_token(page_token)
        page_size = max(1, min(page_size, 100))
        clauses = [
            "owner_user_id = ?",
            "source_profile_id = ?",
            "purge_at > ?",
        ]
        params: list[Any] = [owner_user_id, source_profile_id, _iso(current)]
        if query:
            clauses.append("LOWER(display_label) LIKE ?")
            params.append(f"%{query.casefold()}%")
        where = " AND ".join(clauses)
        rows = self._connection.execute(
            f"SELECT * FROM event_references WHERE {where} "
            "ORDER BY start_at ASC, reference_id ASC LIMIT ? OFFSET ?",
            (*params, page_size + 1, offset),
        ).fetchall()
        items = tuple(self._row_to_reference(row) for row in rows[:page_size])
        next_token = (
            self._encode_page_token(offset + page_size)
            if len(rows) > page_size
            else None
        )
        return ReferencePage(items=items, next_page_token=next_token)

    def is_reference_visible(
        self, reference: EventReference, now: datetime | None = None
    ) -> bool:
        from jobs.retention import calculate_purge_at

        current = now or datetime.now(UTC)
        return (
            reference.has_future_occurrences or calculate_purge_at(reference) > current
        )

    def delete_event_reference(
        self, reference_id: str, *, reason: str = "provider_deleted"
    ) -> bool:
        row = self._connection.execute(
            "SELECT reference_id, external_event_id FROM event_references WHERE reference_id = ?",
            (reference_id,),
        ).fetchone()
        if not row:
            return False
        self._connection.execute(
            "DELETE FROM event_references WHERE reference_id = ?", (reference_id,)
        )
        self._connection.execute(
            "INSERT OR REPLACE INTO reference_tombstones "
            "(reference_id, external_event_id, purged_at, reason) VALUES (?, ?, ?, ?)",
            (
                reference_id,
                row["external_event_id"],
                datetime.now(UTC).isoformat(),
                reason,
            ),
        )
        self._connection.commit()
        return True

    def purge_expired(self, *, now: datetime | None = None) -> int:
        current = now or datetime.now(UTC)
        rows = self._connection.execute(
            "SELECT reference_id, external_event_id, has_future_occurrences "
            "FROM event_references WHERE purge_at <= ?",
            (_iso(current),),
        ).fetchall()
        removed = 0
        for row in rows:
            if row["has_future_occurrences"]:
                continue
            self._connection.execute(
                "DELETE FROM event_references WHERE reference_id = ?",
                (row["reference_id"],),
            )
            self._connection.execute(
                "INSERT OR REPLACE INTO reference_tombstones "
                "(reference_id, external_event_id, purged_at, reason) VALUES (?, ?, ?, ?)",
                (
                    row["reference_id"],
                    row["external_event_id"],
                    current.isoformat(),
                    "retention_expired",
                ),
            )
            removed += 1
        self._connection.commit()
        return removed

    def get_operation(self, operation_id: str) -> OperationRecord | None:
        row = self._connection.execute(
            "SELECT operation_id, operation_type, status, result_json, error_code "
            "FROM operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        if not row:
            return None
        return OperationRecord(
            operation_id=row["operation_id"],
            operation_type=row["operation_type"],
            status=row["status"],
            result_json=row["result_json"],
            error_code=row["error_code"],
        )

    def save_operation(
        self,
        *,
        operation_id: str,
        operation_type: str,
        status: str,
        result: dict[str, Any] | None = None,
        error_code: str | None = None,
    ) -> None:
        self._connection.execute(
            """
            INSERT INTO operations(operation_id, operation_type, status, result_json, error_code, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(operation_id) DO UPDATE SET
                operation_type=excluded.operation_type,
                status=excluded.status,
                result_json=excluded.result_json,
                error_code=excluded.error_code,
                updated_at=excluded.updated_at
            """,
            (
                operation_id,
                operation_type,
                status,
                json.dumps(result, ensure_ascii=False, sort_keys=True)
                if result is not None
                else None,
                error_code,
                datetime.now(UTC).isoformat(),
            ),
        )
        self._connection.commit()

    @staticmethod
    def decode_operation_result(record: OperationRecord) -> dict[str, Any] | None:
        return json.loads(record.result_json) if record.result_json else None

    @staticmethod
    def _encode_page_token(offset: int) -> str:
        return base64.urlsafe_b64encode(str(offset).encode()).decode().rstrip("=")

    @staticmethod
    def _decode_page_token(token: str | None) -> int:
        if not token:
            return 0
        try:
            padding = "=" * (-len(token) % 4)
            value = int(base64.urlsafe_b64decode(token + padding).decode())
        except (ValueError, UnicodeDecodeError, base64.binascii.Error) as exc:
            raise ValueError("invalid page token") from exc
        if value < 0:
            raise ValueError("invalid page token")
        return value

    @staticmethod
    def _row_to_reference(row: sqlite3.Row) -> EventReference:
        return EventReference(
            reference_id=row["reference_id"],
            owner_user_id=row["owner_user_id"],
            source_profile_id=row["source_profile_id"],
            external_calendar_id=row["external_calendar_id"],
            external_event_id=row["external_event_id"],
            display_label=row["display_label"],
            start_at=_parse(row["start_at"]),
            end_at=_parse(row["end_at"]),
            timezone=row["timezone"],
            recurring_parent_id=row["recurring_parent_id"],
            has_future_occurrences=bool(row["has_future_occurrences"]),
            is_all_day=bool(row["is_all_day"]),
        )
