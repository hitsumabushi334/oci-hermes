from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .sqlite import SQLiteReferenceStore, ensure_store


@dataclass(frozen=True, slots=True)
class OperationRecord:
    operation_id: str
    operation_type: str
    status: str
    reference_id: str | None = None
    external_event_id: str | None = None
    result_json: str | None = None
    error_code: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def result(self) -> dict[str, Any] | None:
        if not self.result_json:
            return None
        value = json.loads(self.result_json)
        return value if isinstance(value, dict) else None
    def to_dict(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "operation_type": self.operation_type,
            "status": self.status,
            "reference_id": self.reference_id,
            "external_event_id": self.external_event_id,
            "result_json": self.result_json,
            "error_code": self.error_code,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]
Operation = OperationRecord


def _now() -> datetime:
    return datetime.now(UTC)


def _result_json(result: dict[str, Any] | str | None) -> str | None:
    if result is None:
        return None
    if isinstance(result, str):
        return result
    return json.dumps(result, ensure_ascii=False, sort_keys=True)


def _record_from_row(row: sqlite3.Row | dict[str, Any] | Any | None) -> OperationRecord | None:
    if row is None:
        return None
    if hasattr(row, "operation_id"):
        return OperationRecord(
            operation_id=row.operation_id,
            operation_type=row.operation_type,
            status=row.status,
            reference_id=getattr(row, "reference_id", None),
            external_event_id=getattr(row, "external_event_id", None),
            result_json=getattr(row, "result_json", None),
            error_code=getattr(row, "error_code", None),
            created_at=getattr(row, "created_at", None),
            updated_at=getattr(row, "updated_at", None),
        )

    def value(name: str, default: Any = None) -> Any:
        try:
            return row[name]
        except (IndexError, KeyError, TypeError):
            return default

    def parse(value: str | None) -> datetime | None:
        return datetime.fromisoformat(value) if value else None

    return OperationRecord(
        operation_id=value("operation_id"),
        operation_type=value("operation_type"),
        status=value("status"),
        reference_id=value("reference_id"),
        external_event_id=value("external_event_id"),
        result_json=value("result_json"),
        error_code=value("error_code"),
        created_at=parse(value("created_at")),
        updated_at=parse(value("updated_at")),
    )


def _resolve_store(
    store: SQLiteReferenceStore | sqlite3.Connection | str | Path | Any | None,
    *,
    database: SQLiteReferenceStore | sqlite3.Connection | str | Path | Any | None,
    connection: sqlite3.Connection | None,
) -> tuple[Any, bool]:
    selected = store if store is not None else database
    if selected is None:
        selected = connection
    if selected is None:
        raise ValueError("a profile-local reference store is required")
    if isinstance(selected, SQLiteReferenceStore):
        return selected, False
    if hasattr(selected, "save_operation"):
        return selected, False
    return ensure_store(selected), True


def record_operation(
    store: SQLiteReferenceStore | sqlite3.Connection | str | Path | Any | None = None,
    operation_id: str | None = None,
    operation_type: str | None = None,
    status: str | None = None,
    *,
    reference_id: str | None = None,
    external_event_id: str | None = None,
    result: dict[str, Any] | str | None = None,
    error_code: str | None = None,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
    database: SQLiteReferenceStore | sqlite3.Connection | str | Path | Any | None = None,
    connection: sqlite3.Connection | None = None,
) -> OperationRecord:
    """Record or update one operation without changing its original type."""
    if not operation_id or not operation_type or not status:
        raise ValueError("operation_id, operation_type, and status are required")
    operation_type = operation_type.casefold()
    target, owns_target = _resolve_store(store, database=database, connection=connection)
    try:
        encoded = _result_json(result)
        if isinstance(target, SQLiteReferenceStore):
            existing = get_operation(target, operation_id)
            target.connection.execute(
                """
                INSERT INTO operations (
                    operation_id, operation_type, status, reference_id,
                    external_event_id, result_json, error_code, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(operation_id) DO UPDATE SET
                    operation_type=operations.operation_type,
                    status=excluded.status,
                    reference_id=COALESCE(excluded.reference_id, operations.reference_id),
                    external_event_id=COALESCE(excluded.external_event_id, operations.external_event_id),
                    result_json=COALESCE(excluded.result_json, operations.result_json),
                    error_code=excluded.error_code,
                    updated_at=excluded.updated_at
                """,
                (
                    operation_id,
                    existing.operation_type if existing else operation_type,
                    status,
                    reference_id,
                    external_event_id,
                    encoded,
                    error_code,
                    (created_at or _now()).isoformat(),
                    (updated_at or _now()).isoformat(),
                ),
            )
            target.connection.commit()
            record = get_operation(target, operation_id)
            assert record is not None
            return record

        if not hasattr(target, "save_operation"):
            raise TypeError("store does not implement operation persistence")
        target.save_operation(
            operation_id=operation_id,
            operation_type=operation_type,
            status=status,
            result=(json.loads(encoded) if encoded else None),
            error_code=error_code,
            reference_id=reference_id,
            external_event_id=external_event_id,
            created_at=created_at,
            updated_at=updated_at,
        )
        record = get_operation(target, operation_id)
        if record is None:
            raise RuntimeError("operation store did not return saved operation")
        return record
    finally:
        if owns_target:
            target.close()


def get_operation(
    store: SQLiteReferenceStore | sqlite3.Connection | str | Path | Any,
    operation_id: str,
) -> OperationRecord | None:
    target, owns_target = _resolve_store(store, database=None, connection=None)
    try:
        if isinstance(target, SQLiteReferenceStore):
            row = target.connection.execute(
                "SELECT * FROM operations WHERE operation_id = ?", (operation_id,)
            ).fetchone()
        elif hasattr(target, "get_operation"):
            row = target.get_operation(operation_id)
            if isinstance(row, OperationRecord):
                return row
            if row is None:
                return None
            if hasattr(row, "operation_type"):
                return OperationRecord(
                    operation_id=row.operation_id,
                    operation_type=row.operation_type,
                    status=row.status,
                    reference_id=getattr(row, "reference_id", None),
                    external_event_id=getattr(row, "external_event_id", None),
                    result_json=getattr(row, "result_json", None),
                    error_code=getattr(row, "error_code", None),
                    created_at=getattr(row, "created_at", None),
                    updated_at=getattr(row, "updated_at", None),
                )
            return _record_from_row(row)
        else:
            raise TypeError("store does not implement operation persistence")
        return _record_from_row(row)
    finally:
        if owns_target:
            target.close()


def list_operations(
    store: SQLiteReferenceStore | sqlite3.Connection | str | Path | Any,
    *,
    relation: str = "recent",
    operation_type: str | None = None,
    reference_id: str | None = None,
    owner_user_id: str | None = None,
    source_profile_id: str | None = None,
    limit: int = 50,
) -> tuple[OperationRecord, ...]:
    if relation not in {"recent", "latest", "last"}:
        raise ValueError("unsupported operation relation")
    operation_type = operation_type.casefold() if operation_type else None
    target, owns_target = _resolve_store(store, database=None, connection=None)
    try:
        if isinstance(target, SQLiteReferenceStore):
            clauses = ["1 = 1"]
            params: list[Any] = []
            if operation_type:
                clauses.append("o.operation_type = ?")
                params.append(operation_type)
            if reference_id:
                clauses.append("o.reference_id = ?")
                params.append(reference_id)
            if owner_user_id:
                clauses.append("r.owner_user_id = ?")
                params.append(owner_user_id)
            if source_profile_id:
                clauses.append("r.source_profile_id = ?")
                params.append(source_profile_id)
            rows = target.connection.execute(
                "SELECT o.* FROM operations o LEFT JOIN domain_references r "
                "ON r.reference_id = o.reference_id WHERE "
                + " AND ".join(clauses)
                + " ORDER BY o.updated_at DESC, o.operation_id DESC LIMIT ?",
                (*params, max(1, min(int(limit), 100))),
            ).fetchall()
            return tuple(_record_from_row(row) for row in rows if row is not None)
        if hasattr(target, "list_operations"):
            rows = target.list_operations(
                operation_type=operation_type,
                reference_id=reference_id,
                owner_user_id=owner_user_id,
                source_profile_id=source_profile_id,
                limit=limit,
            )
            return tuple(
                row if isinstance(row, OperationRecord) else _record_from_row(row)
                for row in rows
            )
        raise TypeError("store does not implement operation persistence")
    finally:
        if owns_target:
            target.close()


__all__ = ["Operation", "OperationRecord", "get_operation", "list_operations", "record_operation"]
