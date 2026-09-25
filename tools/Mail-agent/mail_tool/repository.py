from __future__ import annotations

import json
import re
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping

_REPO_ROOT = Path(__file__).resolve().parents[3]
_TOOLS_ROOT = _REPO_ROOT / "tools"
for _path in (_REPO_ROOT, _TOOLS_ROOT):
    if _path.is_dir() and str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
try:
    from tools.domain_reference import DomainReference
except ImportError:
    try:
        from domain_reference import DomainReference
    except ImportError:  # pragma: no cover - incomplete deployment only
        # TODO: switch this local compatibility path to tools.domain_reference.
        DomainReference = None  # type: ignore[assignment,misc]

from .models import MailOperation, MailReference
_SQL_PATH_FORBIDDEN = re.compile(r"(?:;|['\"]|--|/\*|\*/|\x00)")


def validate_database_path(value: str | Path) -> str:
    """Accept a normal SQLite path or :memory:, never SQL/path expressions."""
    raw = str(value).strip()
    if raw == ":memory:":
        return raw
    if not raw or _SQL_PATH_FORBIDDEN.search(raw):
        raise ValueError("database path contains forbidden SQL/path characters")
    if "://" in raw:
        raise ValueError("database URI paths are not allowed")
    path = Path(raw)
    if any(part == ".." for part in path.parts):
        raise ValueError("database path traversal is not allowed")
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def _iso(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value.isoformat()


def _parse(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("stored datetime must be timezone-aware")
    return parsed


def _clean_metadata(value: Mapping[str, Any] | None) -> dict[str, Any]:
    """Keep typed identity metadata and discard accidental message bodies."""
    if not value:
        return {}
    blocked = {"body", "body_text", "content", "raw_body", "message"}

    def clean(item: Any) -> Any:
        if isinstance(item, Mapping):
            return {
                str(key): clean(child)
                for key, child in item.items()
                if str(key).casefold() not in blocked
            }
        if isinstance(item, (list, tuple)):
            return [clean(child) for child in item]
        return item

    return clean(value)


class MailRepository:
    """SQLite store for mail identity snapshots and idempotent operations only."""

    def __init__(self, database_path: str | Path = ":memory:") -> None:
        self.database_path = validate_database_path(database_path)
        self._connection = sqlite3.connect(
            self.database_path, check_same_thread=False, timeout=5
        )
        self._connection.row_factory = sqlite3.Row
        self._migrate()

    def close(self) -> None:
        self._connection.close()

    def _migrate(self) -> None:
        self._connection.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE IF NOT EXISTS mail_references (
                reference_id TEXT PRIMARY KEY,
                owner_user_id TEXT NOT NULL,
                resource_type TEXT NOT NULL CHECK(resource_type IN ('GMAIL_DRAFT', 'GMAIL_THREAD')),
                source_profile_id TEXT NOT NULL,
                external_system TEXT NOT NULL,
                external_resource_id TEXT NOT NULL,
                thread_id TEXT,
                display_label TEXT NOT NULL,
                subject_snapshot TEXT NOT NULL,
                recipient_labels_json TEXT NOT NULL,
                state TEXT NOT NULL,
                classification TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_accessed_at TEXT,
                last_operation_at TEXT,
                last_operation_type TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                UNIQUE(source_profile_id, external_resource_id)
            );
            CREATE INDEX IF NOT EXISTS idx_mail_refs_owner_updated
                ON mail_references(owner_user_id, updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_mail_refs_owner_state
                ON mail_references(owner_user_id, state);
            CREATE TABLE IF NOT EXISTS mail_operations (
                operation_id TEXT PRIMARY KEY,
                operation_type TEXT NOT NULL,
                status TEXT NOT NULL,
                reference_id TEXT,
                external_event_id TEXT,
                result_json TEXT,
                error_code TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        present = {
            row["name"]
            for row in self._connection.execute("PRAGMA table_info(mail_operations)")
        }
        for name, declaration in {
            "reference_id": "TEXT",
            "external_event_id": "TEXT",
            "created_at": "TEXT",
            "updated_at": "TEXT",
        }.items():
            if name not in present:
                self._connection.execute(
                    f"ALTER TABLE mail_operations ADD COLUMN {name} {declaration}"
                )
        now = _iso(datetime.now(UTC))
        self._connection.execute(
            "UPDATE mail_operations SET created_at = COALESCE(created_at, ?), "
            "updated_at = COALESCE(updated_at, ?) WHERE created_at IS NULL OR updated_at IS NULL",
            (now, now),
        )
        self._connection.commit()

    def upsert_reference(self, reference: MailReference) -> None:
        # Validate through the shared typed identity contract when installed.
        if DomainReference is not None:
            DomainReference(
                reference_id=reference.reference_id,
                owner_user_id=reference.owner_user_id,
                resource_type=reference.resource_type,
                source_profile_id=reference.source_profile_id,
                external_resource_id=reference.external_resource_id,
                display_label=reference.display_label,
                state=reference.state.lower(),
                classification=reference.classification.lower(),
                created_at=reference.created_at,
                updated_at=reference.updated_at,
                last_accessed_at=reference.last_accessed_at,
                last_operation_at=reference.last_operation_at,
                last_operation_type=reference.last_operation_type,
                metadata=_clean_metadata(reference.metadata),
            )
        self._connection.execute(
            """
            INSERT INTO mail_references (
                reference_id, owner_user_id, resource_type, source_profile_id,
                external_system, external_resource_id, thread_id, display_label,
                subject_snapshot, recipient_labels_json, state, classification,
                created_at, updated_at, last_accessed_at, last_operation_at,
                last_operation_type, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(reference_id) DO UPDATE SET
                owner_user_id=excluded.owner_user_id,
                resource_type=excluded.resource_type,
                source_profile_id=excluded.source_profile_id,
                external_system=excluded.external_system,
                external_resource_id=excluded.external_resource_id,
                thread_id=excluded.thread_id,
                display_label=excluded.display_label,
                subject_snapshot=excluded.subject_snapshot,
                recipient_labels_json=excluded.recipient_labels_json,
                state=excluded.state,
                classification=excluded.classification,
                updated_at=excluded.updated_at,
                last_accessed_at=excluded.last_accessed_at,
                last_operation_at=excluded.last_operation_at,
                last_operation_type=excluded.last_operation_type,
                metadata_json=excluded.metadata_json
            """,
            (
                reference.reference_id,
                reference.owner_user_id,
                reference.resource_type,
                reference.source_profile_id,
                reference.external_system,
                reference.external_resource_id,
                reference.thread_id,
                reference.display_label,
                reference.subject_snapshot,
                json.dumps(list(reference.recipient_labels), ensure_ascii=False),
                reference.state,
                reference.classification,
                _iso(reference.created_at),
                _iso(reference.updated_at),
                _iso(reference.last_accessed_at) if reference.last_accessed_at else None,
                _iso(reference.last_operation_at)
                if reference.last_operation_at
                else None,
                reference.last_operation_type,
                json.dumps(_clean_metadata(reference.metadata), ensure_ascii=False),
            ),
        )
        self._connection.commit()

    save_reference = upsert_reference

    def get_reference(self, reference_id: str) -> MailReference | None:
        row = self._connection.execute(
            "SELECT * FROM mail_references WHERE reference_id = ?", (reference_id,)
        ).fetchone()
        return self._row_to_reference(row) if row else None

    def get_by_external_resource_id(self, external_resource_id: str) -> MailReference | None:
        row = self._connection.execute(
            """SELECT * FROM mail_references
               WHERE external_resource_id = ? ORDER BY updated_at DESC LIMIT 1""",
            (external_resource_id,),
        ).fetchone()
        return self._row_to_reference(row) if row else None

    def list_recent(
        self,
        *,
        owner_user_id: str,
        query: str | None = None,
        resource_types: tuple[str, ...] = ("GMAIL_DRAFT", "GMAIL_THREAD"),
        limit: int = 20,
    ) -> list[MailReference]:
        safe_limit = max(1, min(int(limit), 100))
        clauses = ["owner_user_id = ?", "state != 'DELETED'", "state != 'REVOKED'"]
        params: list[Any] = [owner_user_id]
        if query and query.strip():
            folded = f"%{query.strip().casefold()}%"
            clauses.append(
                "(lower(display_label) LIKE ? OR lower(subject_snapshot) LIKE ? "
                "OR lower(external_resource_id) LIKE ?)"
            )
            params.extend([folded, folded, folded])
        allowed_types = tuple(
            item for item in resource_types if item in {"GMAIL_DRAFT", "GMAIL_THREAD"}
        )
        if not allowed_types:
            return []
        placeholders = ",".join("?" for _ in allowed_types)
        clauses.append(f"resource_type IN ({placeholders})")
        params.extend(allowed_types)
        params.append(safe_limit)
        rows = self._connection.execute(
            "SELECT * FROM mail_references WHERE "
            + " AND ".join(clauses)
            + " ORDER BY updated_at DESC, reference_id DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._row_to_reference(row) for row in rows]

    def revoke_reference(self, reference_id: str, *, operation_type: str = "REVOKE") -> bool:
        now = _iso(datetime.now(UTC))
        cursor = self._connection.execute(
            """UPDATE mail_references
               SET state = 'REVOKED', updated_at = ?, last_operation_at = ?,
                   last_operation_type = ?
               WHERE reference_id = ? AND state != 'REVOKED'""",
            (now, now, operation_type, reference_id),
        )
        self._connection.commit()
        return cursor.rowcount == 1

    def save_operation(
        self,
        *,
        operation_id: str,
        operation_type: str,
        status: str,
        result: Mapping[str, Any] | None = None,
        error_code: str | None = None,
        reference_id: str | None = None,
        external_event_id: str | None = None,
    ) -> None:
        now = _iso(datetime.now(UTC))
        self._connection.execute(
            """INSERT INTO mail_operations
               (operation_id, operation_type, status, reference_id,
                external_event_id, result_json, error_code, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(operation_id) DO UPDATE SET
                 operation_type=excluded.operation_type,
                 status=excluded.status,
                 reference_id=excluded.reference_id,
                 external_event_id=excluded.external_event_id,
                 result_json=excluded.result_json,
                 error_code=excluded.error_code,
                 updated_at=excluded.updated_at""",
            (
                operation_id,
                operation_type,
                status,
                reference_id,
                external_event_id,
                json.dumps(result, ensure_ascii=False, default=str) if result else None,
                error_code,
                now,
                now,
            ),
        )
        self._connection.commit()

    def get_operation(self, operation_id: str) -> MailOperation | None:
        row = self._connection.execute(
            "SELECT * FROM mail_operations WHERE operation_id = ?", (operation_id,)
        ).fetchone()
        if row is None:
            return None
        return MailOperation(
            operation_id=row["operation_id"],
            operation_type=row["operation_type"],
            status=row["status"],
            reference_id=row["reference_id"],
            external_event_id=row["external_event_id"],
            result_json=row["result_json"],
            error_code=row["error_code"],
            created_at=_parse(row["created_at"]),
            updated_at=_parse(row["updated_at"]),
        )

    @staticmethod
    def decode_operation_result(operation: MailOperation) -> dict[str, Any] | None:
        if not operation.result_json:
            return None
        loaded = json.loads(operation.result_json)
        return loaded if isinstance(loaded, dict) else None

    def search(self, *, owner_user_id: str, expression: str, limit: int = 5) -> list[MailReference]:
        folded = expression.strip().casefold()
        if not folded:
            return []
        like = f"%{folded}%"
        rows = self._connection.execute(
            """SELECT * FROM mail_references
               WHERE owner_user_id = ? AND state NOT IN ('DELETED', 'REVOKED')
                 AND (lower(reference_id) = ? OR lower(external_resource_id) = ?
                      OR lower(display_label) LIKE ? OR lower(subject_snapshot) LIKE ?
                      OR lower(COALESCE(thread_id, '')) = ?)
               ORDER BY
                 CASE WHEN lower(reference_id) = ? THEN 0
                      WHEN lower(external_resource_id) = ? THEN 1
                      ELSE 2 END,
                 updated_at DESC
               LIMIT ?""",
            (
                owner_user_id,
                folded,
                folded,
                like,
                like,
                folded,
                folded,
                folded,
                max(1, min(int(limit), 5)),
            ),
        ).fetchall()
        return [self._row_to_reference(row) for row in rows]

    @staticmethod
    def _row_to_reference(row: sqlite3.Row) -> MailReference:
        return MailReference(
            reference_id=row["reference_id"],
            owner_user_id=row["owner_user_id"],
            resource_type=row["resource_type"],
            source_profile_id=row["source_profile_id"],
            external_system=row["external_system"],
            external_resource_id=row["external_resource_id"],
            thread_id=row["thread_id"],
            display_label=row["display_label"],
            subject_snapshot=row["subject_snapshot"],
            recipient_labels=tuple(json.loads(row["recipient_labels_json"])),
            state=row["state"],
            classification=row["classification"],
            created_at=_parse(row["created_at"]) or datetime.now(UTC),
            updated_at=_parse(row["updated_at"]) or datetime.now(UTC),
            last_accessed_at=_parse(row["last_accessed_at"]),
            last_operation_at=_parse(row["last_operation_at"]),
            last_operation_type=row["last_operation_type"],
            metadata=json.loads(row["metadata_json"] or "{}"),
        )

MailReferenceRepository = MailRepository
