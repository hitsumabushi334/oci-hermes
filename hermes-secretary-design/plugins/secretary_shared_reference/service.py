from __future__ import annotations

import json
import math
import re
import sqlite3
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

_REPO_ROOT = Path(__file__).resolve().parents[3]
_TOOLS_ROOT = _REPO_ROOT / "tools"
for _path in (_REPO_ROOT, _TOOLS_ROOT):
    if _path.is_dir() and str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
try:
    # The shared domain identity is the common typed contract for all domains.
    from tools.domain_reference.base import DomainReference
except ImportError:
    try:
        from domain_reference.base import DomainReference
    except ImportError:  # pragma: no cover - only for incomplete deployments
        # TODO: switch this local compatibility type to tools.domain_reference.
        from dataclasses import dataclass, field

        @dataclass(frozen=True, slots=True)
        class DomainReference:  # type: ignore[no-redef]
            reference_id: str
            owner_user_id: str
            resource_type: str
            source_profile_id: str
            external_resource_id: str
            display_label: str
            state: str = "active"
            classification: str = "internal"
            created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
            updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
            last_accessed_at: datetime | None = None
            last_operation_at: datetime | None = None
            last_operation_type: str | None = None
            metadata: Mapping[str, Any] = field(default_factory=dict)


_PATH_FORBIDDEN = re.compile(r"(?:;|['\"]|--|/\*|\*/|\x00)")
_VALID_PROFILE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
_VALID_RESOURCE = {
    "CALENDAR_EVENT",
    "GMAIL_DRAFT",
    "GMAIL_THREAD",
    "ARTIFACT",
    "OBSIDIAN_NOTE",
    "DISCUSSION_WORKING_ARTIFACT",
    "DECISION_RECORD",
}
_READ_PROFILES = {
    "general",
    "worker",
    "calendar",
    "mail",
    "researcher",
    "discussion",
    "librarian",
    "briefing",
    "bot_admin",
    "pi",
    "analysis",
}
_WRITE_PROFILE_BY_RESOURCE = {
    "CALENDAR_EVENT": "calendar",
    "GMAIL_DRAFT": "mail",
    "GMAIL_THREAD": "mail",
    "ARTIFACT": "analysis",
    "OBSIDIAN_NOTE": "librarian",
    "DISCUSSION_WORKING_ARTIFACT": "discussion",
    "DECISION_RECORD": "discussion",
}
_WRITE_PROFILES = frozenset(_WRITE_PROFILE_BY_RESOURCE.values()) | {"bot_admin"}
_KNOWN_SOURCE_PROFILES = frozenset(
    _READ_PROFILES | set(_WRITE_PROFILE_BY_RESOURCE.values()) | {"discussion_moa", "ops"}
)
_DETAIL_KEYS = frozenset(
    {
        "tags",
        "labels",
        "confidence",
        "status",
        "source_url",
        "mime_type",
        "size_bytes",
        "checksum",
        "classification",
    }
)
_REFERENCE_STATES = frozenset(
    {"ACTIVE", "DELETED", "STALE", "UNKNOWN", "UNAVAILABLE", "ARCHIVED"}
)
_CLASSIFICATIONS = frozenset({"PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"})
_CHECKSUM = re.compile(r"^[0-9a-fA-F]{1,128}$")
_MAX_DETAIL_TOKEN_CHARS = 100
_MAX_MIME_TYPE_CHARS = 200
_MAX_SOURCE_URL_CHARS = 500
_MAX_DISPLAY_LABEL_CHARS = 200
_MAX_DISPLAY_TOKEN_CHARS = 64
_DISPLAY_LABEL_TOKEN = re.compile(rf"\S{{{_MAX_DISPLAY_TOKEN_CHARS + 1},}}")

_MAX_METADATA_BYTES = 8 * 1024


def validate_database_path(value: str | Path) -> str:
    raw = str(value).strip()
    if raw == ":memory:":
        return raw
    if not raw or _PATH_FORBIDDEN.search(raw):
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

def _clean(value: Any, *, path: str, depth: int = 0, key: str | None = None) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{path} must be an object")
    if depth:
        raise ValueError(f"{path} nested objects are not allowed")
    cleaned: dict[str, Any] = {}
    for item_key, item in value.items():
        if not isinstance(item_key, str) or item_key not in _DETAIL_KEYS:
            raise ValueError(f"{path} contains a forbidden key")
        item_path = f"{path}.{item_key}"
        if item_key in {"tags", "labels"}:
            if not isinstance(item, list):
                raise ValueError(f"{item_path} must be a list of strings")
            entries: list[str] = []
            for index, entry in enumerate(item):
                if (
                    not isinstance(entry, str)
                    or not entry
                    or len(entry) > _MAX_DETAIL_TOKEN_CHARS
                    or "\r" in entry
                    or "\n" in entry
                ):
                    raise ValueError(
                        f"{item_path}[{index}] must be a short single-line string"
                    )
                entries.append(entry)
            cleaned[item_key] = entries
            continue
        if item_key == "confidence":
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise ValueError(f"{item_path} must be a number between 0 and 1")
            if not math.isfinite(item) or not 0 <= item <= 1:
                raise ValueError(f"{item_path} must be a number between 0 and 1")
            cleaned[item_key] = float(item)
            continue
        if item_key in {"status", "classification"}:
            if not isinstance(item, str):
                raise ValueError(f"{item_path} is invalid")
            normalized = item.strip().upper()
            allowed = _REFERENCE_STATES if item_key == "status" else _CLASSIFICATIONS
            if normalized not in allowed:
                raise ValueError(f"{item_path} is invalid")
            cleaned[item_key] = normalized
            continue
        if item_key == "source_url":
            if (
                not isinstance(item, str)
                or not item
                or len(item) > _MAX_SOURCE_URL_CHARS
                or "\r" in item
                or "\n" in item
            ):
                raise ValueError(
                    f"{item_path} must be an http or https URL of at most 500 characters"
                )
            try:
                parsed = urlsplit(item)
            except ValueError as exc:
                raise ValueError(
                    f"{item_path} must be an http or https URL of at most 500 characters"
                ) from exc
            if parsed.scheme.casefold() not in {"http", "https"} or not parsed.netloc:
                raise ValueError(f"{item_path} must be an http or https URL")
            cleaned[item_key] = item
            continue
        if item_key == "mime_type":
            if (
                not isinstance(item, str)
                or not item
                or len(item) > _MAX_MIME_TYPE_CHARS
                or "\r" in item
                or "\n" in item
            ):
                raise ValueError(f"{item_path} must be a short string")
            cleaned[item_key] = item
            continue
        if item_key == "size_bytes":
            if isinstance(item, bool) or not isinstance(item, int) or item < 0:
                raise ValueError(f"{item_path} must be a non-negative integer")
            cleaned[item_key] = item
            continue
        if item_key == "checksum":
            if (
                not isinstance(item, str)
                or not _CHECKSUM.fullmatch(item)
            ):
                raise ValueError(f"{item_path} must be a hexadecimal string")
            cleaned[item_key] = item
            continue
        raise ValueError(f"{item_path} is invalid")
    return cleaned


class SharedReferenceService:
    """Bounded typed identity registry; never stores mail/calendar bodies."""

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
            CREATE TABLE IF NOT EXISTS shared_references (
                reference_id TEXT PRIMARY KEY,
                owner_user_id TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                source_profile_id TEXT NOT NULL,
                source_channel_id TEXT NOT NULL,
                source_thread_id TEXT,
                source_session_id TEXT NOT NULL,
                source_message_id TEXT NOT NULL,
                external_system TEXT NOT NULL,
                external_resource_id TEXT NOT NULL,
                display_label TEXT NOT NULL,
                registered_at TEXT NOT NULL,
                last_operation_at TEXT NOT NULL,
                last_operation_type TEXT NOT NULL,
                state TEXT NOT NULL,
                classification TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_accessed_at TEXT,
                detail_json TEXT NOT NULL DEFAULT '{}',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                UNIQUE(source_profile_id, external_system, external_resource_id)
            );
            CREATE INDEX IF NOT EXISTS idx_shared_owner_updated
                ON shared_references(owner_user_id, updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_shared_owner_type
                ON shared_references(owner_user_id, resource_type, state);
            """
        )
        self._connection.commit()

    def create(
        self, data: Mapping[str, Any], *, caller_profile: str
    ) -> dict[str, Any]:
        denied = self._check_caller(caller_profile, write=True)
        if denied:
            return denied
        if not isinstance(data, Mapping):
            return {"status": "denied", "error": "reference payload must be an object"}
        try:
            payload = dict(data)
            reference = self._validate_payload(payload, caller_profile)
        except ValueError as exc:
            return {"status": "denied", "error": str(exc)}
        existing = self._connection.execute(
            """SELECT * FROM shared_references
               WHERE reference_id = ?""",
            (reference["reference_id"],),
        ).fetchone()
        if existing is not None:
            if self._row_identity(existing) == self._row_identity(reference):
                existing_result = self._row_to_dict(existing)
                return {
                    "status": "completed",
                    "reference_id": reference["reference_id"],
                    "reference": existing_result,
                    "idempotent": True,
                }
            return {"status": "conflict", "error": "reference_id already exists"}
        try:
            self._connection.execute(
                """INSERT INTO shared_references (
                    reference_id, owner_user_id, resource_type, source_profile_id,
                    source_channel_id, source_thread_id, source_session_id,
                    source_message_id, external_system, external_resource_id,
                    display_label, registered_at, last_operation_at,
                    last_operation_type, state, classification, created_at,
                    updated_at, last_accessed_at, detail_json, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    reference["reference_id"],
                    reference["owner_user_id"],
                    reference["resource_type"],
                    reference["source_profile_id"],
                    reference["source_channel_id"],
                    reference["source_thread_id"],
                    reference["source_session_id"],
                    reference["source_message_id"],
                    reference["external_system"],
                    reference["external_resource_id"],
                    reference["display_label"],
                    reference["registered_at"],
                    reference["last_operation_at"],
                    reference["last_operation_type"],
                    reference["state"],
                    reference["classification"],
                    reference["created_at"],
                    reference["updated_at"],
                    reference["last_accessed_at"],
                    reference["detail_json"],
                    reference["metadata_json"],
                ),
            )
            self._connection.commit()
        except sqlite3.IntegrityError:
            return {"status": "conflict", "error": "external identity already exists"}
        result = self._row_to_dict_by_payload(reference)
        return {
            "status": "completed",
            "reference_id": reference["reference_id"],
            "reference": result,
        }

    def resolve(
        self,
        *,
        owner_user_id: str,
        expression: str,
        resource_types: list[str] | tuple[str, ...] | None = None,
        source_channel_id: str | None = None,
        source_thread_id: str | None = None,
        now: datetime | None = None,
        caller_profile: str,
    ) -> dict[str, Any]:
        denied = self._check_caller(caller_profile)
        if denied:
            return denied
        try:
            owner = _required(owner_user_id, "owner_user_id")
            query = _required(expression, "expression")
        except ValueError as exc:
            return {"status": "denied", "error": str(exc)}
        types = tuple(resource_types or ())
        if any(item not in _VALID_RESOURCE for item in types):
            return {"status": "denied", "error": "unknown resource type"}
        clauses = [
            "owner_user_id = ?",
            "state NOT IN ('DELETED', 'REVOKED', 'ARCHIVED')",
            (
                "(lower(reference_id) = ? OR lower(external_resource_id) = ? "
                "OR lower(display_label) LIKE ?)"
            ),
        ]
        folded = query.casefold()
        params: list[Any] = [owner, folded, folded, f"%{folded}%"]
        if types:
            placeholders = ",".join("?" for _ in types)
            clauses.append(f"resource_type IN ({placeholders})")
            params.extend(types)
        if source_channel_id is not None:
            clauses.append("source_channel_id = ?")
            params.append(source_channel_id)
        if source_thread_id is not None:
            clauses.append("source_thread_id = ?")
            params.append(source_thread_id)
        params.append(5)
        rows = self._connection.execute(
            "SELECT * FROM shared_references WHERE "
            + " AND ".join(clauses)
            + " ORDER BY CASE WHEN lower(reference_id) = ? THEN 0 ELSE 1 END, updated_at DESC LIMIT ?",
            [*params[:-1], folded, params[-1]],
        ).fetchall()
        candidates = [self._row_to_dict(row) for row in rows]
        if not candidates:
            return {"status": "not_found", "selected_reference_id": None, "candidates": []}
        if len(candidates) > 1:
            return {
                "status": "ambiguous",
                "selected_reference_id": None,
                "candidates": candidates,
            }
        return {
            "status": "resolved",
            "selected_reference_id": candidates[0]["reference_id"],
            "candidates": candidates,
        }

    def revoke(
        self, reference_id: str, *, owner_user_id: str, caller_profile: str
    ) -> dict[str, Any]:
        denied = self._check_caller(caller_profile, write=True)
        if denied:
            return denied
        try:
            reference_id = _required(reference_id, "reference_id")
            owner = _required(owner_user_id, "owner_user_id")
            profile = _required(caller_profile, "caller_profile")
        except ValueError as exc:
            return {"status": "denied", "error": str(exc)}
        row = self._connection.execute(
            "SELECT * FROM shared_references WHERE reference_id = ?", (reference_id,)
        ).fetchone()
        if row is None:
            return {"status": "not_found", "error": "reference not found"}
        if profile != "bot_admin" and row["owner_user_id"] != owner:
            return {"status": "denied", "error": "owner cannot revoke reference"}
        if profile != row["source_profile_id"] and profile != "bot_admin":
            return {"status": "denied", "error": "caller profile cannot revoke reference"}
        now = _iso(datetime.now(UTC))
        self._connection.execute(
            """UPDATE shared_references
               SET state = 'DELETED', updated_at = ?, last_operation_at = ?,
                   last_operation_type = 'DELETE'
               WHERE reference_id = ?""",
            (now, now, reference_id),
        )
        self._connection.commit()
        return {"status": "completed", "reference_id": reference_id, "state": "DELETED"}

    def list_recent(
        self,
        *,
        owner_user_id: str,
        caller_profile: str,
        resource_types: list[str] | tuple[str, ...] | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        denied = self._check_caller(caller_profile)
        if denied:
            return denied
        try:
            owner = _required(owner_user_id, "owner_user_id")
        except ValueError as exc:
            return {"status": "denied", "error": str(exc)}
        types = tuple(resource_types or ())
        if any(item not in _VALID_RESOURCE for item in types):
            return {"status": "denied", "error": "unknown resource type"}
        clauses = [
            "owner_user_id = ?",
            "state NOT IN ('DELETED', 'REVOKED', 'ARCHIVED')",
        ]
        params: list[Any] = [owner]
        if types:
            placeholders = ",".join("?" for _ in types)
            clauses.append(f"resource_type IN ({placeholders})")
            params.extend(types)
        params.append(max(1, min(int(limit), 100)))
        rows = self._connection.execute(
            "SELECT * FROM shared_references WHERE "
            + " AND ".join(clauses)
            + " ORDER BY updated_at DESC, reference_id DESC LIMIT ?",
            params,
        ).fetchall()
        return {
            "status": "completed",
            "items": [self._row_to_dict(row) for row in rows],
        }

    def _check_caller(self, caller_profile: str, *, write: bool = False) -> dict[str, Any] | None:
        if not isinstance(caller_profile, str) or not _VALID_PROFILE.fullmatch(caller_profile):
            return {"status": "denied", "error": "caller profile is invalid"}
        allowed_profiles = _WRITE_PROFILES if write else _READ_PROFILES
        if caller_profile not in allowed_profiles:
            return {"status": "denied", "error": "caller profile is not allowed"}
        return None


    @staticmethod
    def _validate_payload(payload: dict[str, Any], caller_profile: str) -> dict[str, Any]:
        resource_type = payload.get("resource_type")
        if not isinstance(resource_type, str):
            raise ValueError("resource_type is invalid")
        resource_type = resource_type.strip().upper()
        if resource_type not in _VALID_RESOURCE:
            raise ValueError("resource_type is invalid")
        source_profile = payload.get("source_profile_id")
        if not isinstance(source_profile, str):
            raise ValueError("source_profile_id is invalid")
        source_profile = source_profile.strip()
        if not _VALID_PROFILE.fullmatch(source_profile):
            raise ValueError("source_profile_id is invalid")
        if source_profile not in _KNOWN_SOURCE_PROFILES:
            raise ValueError("source_profile_id is unknown")
        if caller_profile != "bot_admin" and source_profile != caller_profile:
            raise ValueError("source_profile_id must match caller profile")
        expected = _WRITE_PROFILE_BY_RESOURCE.get(resource_type)
        if caller_profile != "bot_admin" and expected != caller_profile:
            raise ValueError("caller profile cannot create this resource type")
        reference_id = str(payload.get("reference_id") or f"ref_{uuid4().hex}").strip()
        if not re.fullmatch(r"ref_[A-Za-z0-9_-]+", reference_id):
            raise ValueError("reference_id is invalid")
        owner = _required(payload.get("owner_user_id"), "owner_user_id")
        external_id = _required(payload.get("external_resource_id"), "external_resource_id")
        label = _required(payload.get("display_label"), "display_label")
        if (
            len(label) > _MAX_DISPLAY_LABEL_CHARS
            or "\r" in label
            or "\n" in label
            or _DISPLAY_LABEL_TOKEN.search(label)
        ):
            raise ValueError("display_label must be a short single-line label")

        classification = str(payload.get("classification", "INTERNAL")).strip().upper()
        if classification not in {"PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"}:
            raise ValueError("classification is invalid")
        now = datetime.now(UTC)
        registered_at = _datetime_value(payload.get("registered_at"), now)
        operation_at = _datetime_value(payload.get("last_operation_at"), registered_at)
        created_at = _datetime_value(payload.get("created_at"), registered_at)
        updated_at = _datetime_value(payload.get("updated_at"), operation_at)
        detail_value = payload.get("detail", {})
        metadata_value = payload.get("metadata", {})
        if not isinstance(detail_value, Mapping):
            raise ValueError("detail must be an object")
        if not isinstance(metadata_value, Mapping):
            raise ValueError("metadata must be an object")
        detail = _clean(detail_value, path="detail")
        metadata = _clean(metadata_value, path="metadata")
        serialized_metadata = json.dumps(
            {"detail": detail, "metadata": metadata},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(serialized_metadata) > _MAX_METADATA_BYTES:
            raise ValueError("detail and metadata exceed 8 KiB")
        # Build the shared typed identity so malformed identity values fail closed.
        DomainReference(
            reference_id=reference_id,
            owner_user_id=owner,
            resource_type=resource_type,
            source_profile_id=source_profile,
            external_resource_id=external_id,
            display_label=label,
            state="active",
            classification=classification.lower(),
            created_at=created_at,
            updated_at=updated_at,
            last_operation_at=operation_at,
            last_operation_type=str(payload.get("last_operation_type", "CREATE")),
            metadata={**detail, **metadata},
        )
        return {
            "reference_id": reference_id,
            "owner_user_id": owner,
            "resource_type": resource_type,
            "source_profile_id": source_profile,
            "source_channel_id": str(payload.get("source_channel_id", "")),
            "source_thread_id": payload.get("source_thread_id"),
            "source_session_id": str(payload.get("source_session_id", "")),
            "source_message_id": str(payload.get("source_message_id", "")),
            "external_system": str(
                payload.get(
                    "external_system",
                    "GMAIL" if resource_type.startswith("GMAIL") else resource_type,
                )
            ).upper(),
            "external_resource_id": external_id,
            "display_label": label,
            "registered_at": _iso(registered_at),
            "last_operation_at": _iso(operation_at),
            "last_operation_type": str(payload.get("last_operation_type", "CREATE")).upper(),
            "state": str(payload.get("state", "ACTIVE")).upper(),
            "classification": classification,
            "created_at": _iso(created_at),
            "updated_at": _iso(updated_at),
            "last_accessed_at": None,
            "detail_json": json.dumps(detail, ensure_ascii=False),
            "metadata_json": json.dumps(metadata, ensure_ascii=False),
        }
    @staticmethod
    def _row_identity(row: sqlite3.Row | Mapping[str, Any]) -> tuple[str, ...]:
        keys = ("owner_user_id", "resource_type", "source_profile_id", "external_resource_id")
        return tuple(str(row[key]) for key in keys)

    @classmethod
    def _row_to_dict_by_payload(cls, payload: Mapping[str, Any]) -> dict[str, Any]:
        result = dict(payload)
        result["detail"] = json.loads(str(result.pop("detail_json", "{}")))
        result["metadata"] = json.loads(str(result.pop("metadata_json", "{}")))
        return result

    @classmethod
    def _row_to_dict(cls, row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["detail"] = json.loads(result.pop("detail_json") or "{}")
        result["metadata"] = json.loads(result.pop("metadata_json") or "{}")

        return result


ReferenceService = SharedReferenceService


def _required(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _datetime_value(value: Any, default: datetime) -> datetime:
    if value is None:
        return default
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value)
    else:
        raise ValueError("datetime fields must be ISO strings")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("datetime fields must be timezone-aware")
    return parsed
