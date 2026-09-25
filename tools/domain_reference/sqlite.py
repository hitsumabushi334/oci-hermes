from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable

from .base import DomainReference, utc_now

_PROFILE_ID = re.compile(r"^[a-z][a-z0-9_]{0,47}$")


def profile_db_path(profile_id: str, root: str | Path | None = None) -> Path:
    """Return a database path dedicated to one Hermes profile."""
    if not isinstance(profile_id, str) or not _PROFILE_ID.fullmatch(profile_id):
        raise ValueError("profile_id must match ^[a-z][a-z0-9_]{0,47}$")
    base = Path(root) if root is not None else Path.home() / ".hermes" / "references"
    return base / profile_id / "references.db"


def open_profile_database(
    profile_id: str, *, root: str | Path | None = None
) -> SQLiteReferenceStore:
    path = profile_db_path(profile_id, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    return SQLiteReferenceStore(path)


class SQLiteReferenceStore:
    """Bounded typed persistence for one profile's domain references."""

    def __init__(
        self, database: str | Path | sqlite3.Connection = ":memory:"
    ) -> None:
        self._owns_connection = not isinstance(database, sqlite3.Connection)
        if self._owns_connection:
            self._connection = sqlite3.connect(
                str(database), check_same_thread=False
            )
        else:
            self._connection = database
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._migrate()

    @property
    def connection(self) -> sqlite3.Connection:
        return self._connection

    def close(self) -> None:
        if self._owns_connection:
            self._connection.close()

    def _migrate(self) -> None:
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS domain_references (
                reference_id TEXT PRIMARY KEY,
                owner_user_id TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                source_profile_id TEXT NOT NULL,
                external_resource_id TEXT NOT NULL,
                display_label TEXT NOT NULL,
                state TEXT NOT NULL,
                classification TEXT NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_accessed_at TEXT,
                last_operation_at TEXT,
                last_operation_type TEXT,
                purge_at TEXT
            );
            CREATE TABLE IF NOT EXISTS operations (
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
        self._ensure_columns(
            "domain_references",
            {
                "last_accessed_at": "TEXT",
                "last_operation_at": "TEXT",
                "last_operation_type": "TEXT",
                "purge_at": "TEXT",
            },
        )
        self._ensure_columns(
            "operations",
            {
                "reference_id": "TEXT",
                "external_event_id": "TEXT",
                "created_at": "TEXT",
            },
        )
        self._connection.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_domain_references_owner
                ON domain_references(owner_user_id, source_profile_id, resource_type);
            CREATE INDEX IF NOT EXISTS idx_domain_references_access
                ON domain_references(owner_user_id, last_accessed_at DESC);
            CREATE INDEX IF NOT EXISTS idx_operations_recent
                ON operations(operation_type, updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_operations_reference
                ON operations(reference_id, updated_at DESC);
            """
        )
        self._connection.execute(
            "UPDATE operations SET created_at = updated_at WHERE created_at IS NULL"
        )
        self._connection.commit()

    def _ensure_columns(self, table: str, columns: dict[str, str]) -> None:
        present = {
            row["name"]
            for row in self._connection.execute(f"PRAGMA table_info({table})")
        }
        for name, declaration in columns.items():
            if name not in present:
                self._connection.execute(
                    f"ALTER TABLE {table} ADD COLUMN {name} {declaration}"
                )

    def upsert_reference(self, reference: DomainReference) -> DomainReference:
        self._connection.execute(
            """
            INSERT INTO domain_references (
                reference_id, owner_user_id, resource_type, source_profile_id,
                external_resource_id, display_label, state, classification,
                metadata_json, created_at, updated_at, last_accessed_at,
                last_operation_at, last_operation_type
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(reference_id) DO UPDATE SET
                owner_user_id=excluded.owner_user_id,
                resource_type=excluded.resource_type,
                source_profile_id=excluded.source_profile_id,
                external_resource_id=excluded.external_resource_id,
                display_label=excluded.display_label,
                state=excluded.state,
                classification=excluded.classification,
                metadata_json=excluded.metadata_json,
                updated_at=excluded.updated_at,
                last_accessed_at=COALESCE(excluded.last_accessed_at, domain_references.last_accessed_at),
                last_operation_at=COALESCE(excluded.last_operation_at, domain_references.last_operation_at),
                last_operation_type=COALESCE(excluded.last_operation_type, domain_references.last_operation_type)
            """,
            (
                reference.reference_id,
                reference.owner_user_id,
                reference.resource_type,
                reference.source_profile_id,
                reference.external_resource_id,
                reference.display_label,
                reference.state,
                reference.classification,
                json.dumps(dict(reference.metadata), ensure_ascii=False, sort_keys=True),
                reference.created_at.isoformat(),
                reference.updated_at.isoformat(),
                reference.last_accessed_at.isoformat()
                if reference.last_accessed_at
                else None,
                reference.last_operation_at.isoformat()
                if reference.last_operation_at
                else None,
                reference.last_operation_type,
            ),
        )
        self._connection.commit()
        return reference

    def get_reference(
        self, reference_id: str, *, owner_user_id: str | None = None, touch: bool = False
    ) -> DomainReference | None:
        clauses = ["reference_id = ?"]
        params: list[Any] = [reference_id]
        if owner_user_id is not None:
            clauses.append("owner_user_id = ?")
            params.append(owner_user_id)
        row = self._connection.execute(
            "SELECT * FROM domain_references WHERE " + " AND ".join(clauses), params
        ).fetchone()
        if row is None:
            return None
        if touch:
            self.touch_reference(reference_id)
            row = self._connection.execute(
                "SELECT * FROM domain_references WHERE reference_id = ?",
                (reference_id,),
            ).fetchone()
        return self._row_to_reference(row)

    def touch_reference(self, reference_id: str, *, at: datetime | None = None) -> bool:
        current = at or utc_now()
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("at must be timezone-aware")
        changed = self._connection.execute(
            "UPDATE domain_references SET last_accessed_at = ? WHERE reference_id = ?",
            (current.isoformat(), reference_id),
        ).rowcount
        self._connection.commit()
        return bool(changed)

    def list_candidates(
        self,
        *,
        owner_user_id: str | None = None,
        source_profile_id: str | None = None,
        resource_type: str | None = None,
        query: str | None = None,
        relation: str = "recent",
        limit: int = 50,
    ) -> tuple[DomainReference, ...]:
        limit = max(1, min(int(limit), 100))
        clauses = ["state NOT IN ('deleted', 'archived')"]
        params: list[Any] = []
        for column, value in (
            ("owner_user_id", owner_user_id),
            ("source_profile_id", source_profile_id),
            ("resource_type", resource_type),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        if query:
            clauses.append("LOWER(display_label) LIKE ?")
            params.append(f"%{query.casefold()}%")
        order = "last_accessed_at DESC, updated_at DESC, reference_id ASC"
        if relation not in {"recent", "latest", "last"}:
            raise ValueError("unsupported reference relation")
        rows = self._connection.execute(
            "SELECT * FROM domain_references WHERE "
            + " AND ".join(clauses)
            + f" ORDER BY {order} LIMIT ?",
            (*params, limit),
        ).fetchall()
        return tuple(self._row_to_reference(row) for row in rows)

    def list_operation_rows(
        self,
        *,
        owner_user_id: str | None = None,
        source_profile_id: str | None = None,
        operation_type: str | None = None,
        limit: int = 50,
    ) -> tuple[sqlite3.Row, ...]:
        clauses = ["1 = 1"]
        params: list[Any] = []
        if operation_type is not None:
            clauses.append("o.operation_type = ?")
            params.append(operation_type)
        if owner_user_id is not None:
            clauses.append("r.owner_user_id = ?")
            params.append(owner_user_id)
        if source_profile_id is not None:
            clauses.append("r.source_profile_id = ?")
            params.append(source_profile_id)
        rows = self._connection.execute(
            "SELECT o.* FROM operations o LEFT JOIN domain_references r "
            "ON r.reference_id = o.reference_id WHERE "
            + " AND ".join(clauses)
            + " ORDER BY o.updated_at DESC, o.operation_id DESC LIMIT ?",
            (*params, max(1, min(int(limit), 100))),
        ).fetchall()
        return tuple(rows)

    def purge_expired(self, *, now: datetime | None = None) -> int:
        current = now or utc_now()
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        removed = self._connection.execute(
            "DELETE FROM domain_references WHERE purge_at IS NOT NULL AND purge_at <= ?",
            (current.isoformat(),),
        ).rowcount
        self._connection.commit()
        return int(removed)

    def _row_to_reference(self, row: sqlite3.Row) -> DomainReference:
        def parse(value: str | None) -> datetime | None:
            return datetime.fromisoformat(value) if value else None

        metadata = json.loads(row["metadata_json"] or "{}")
        if not isinstance(metadata, dict):
            metadata = {}
        created_at = parse(row["created_at"])
        updated_at = parse(row["updated_at"])
        assert created_at is not None and updated_at is not None
        return DomainReference(
            reference_id=row["reference_id"],
            owner_user_id=row["owner_user_id"],
            resource_type=row["resource_type"],
            source_profile_id=row["source_profile_id"],
            external_resource_id=row["external_resource_id"],
            display_label=row["display_label"],
            state=row["state"],
            classification=row["classification"],
            created_at=created_at,
            updated_at=updated_at,
            last_accessed_at=parse(row["last_accessed_at"]),
            last_operation_at=parse(row["last_operation_at"]),
            last_operation_type=row["last_operation_type"],
            metadata=metadata,
        )


SQLiteStore = SQLiteReferenceStore
open_profile_db = open_profile_database
profile_database_path = profile_db_path
connect_profile_db = open_profile_database
get_profile_db_path = profile_db_path
ProfileSQLiteStore = SQLiteReferenceStore



def ensure_store(
    store: SQLiteReferenceStore | sqlite3.Connection | str | Path,
) -> SQLiteReferenceStore:
    return store if isinstance(store, SQLiteReferenceStore) else SQLiteReferenceStore(store)


__all__ = [
    "SQLiteReferenceStore",
    "SQLiteStore",
    "ProfileSQLiteStore",
    "connect_profile_db",
    "ensure_store",
    "get_profile_db_path",
    "open_profile_database",
    "open_profile_db",
    "profile_db_path",
    "profile_database_path",
]
