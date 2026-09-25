from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Mapping
from mail_adapter.protocol import ExternalMailResource


@dataclass(frozen=True, slots=True)
class MailReference:
    reference_id: str
    owner_user_id: str
    resource_type: str
    source_profile_id: str
    external_resource_id: str
    display_label: str
    external_system: str = "GMAIL"
    thread_id: str | None = None
    subject_snapshot: str = ""
    recipient_labels: tuple[str, ...] = ()
    state: str = "ACTIVE"
    classification: str = "INTERNAL"
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    last_accessed_at: datetime | None = None
    last_operation_at: datetime | None = None
    last_operation_type: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in (
            "created_at",
            "updated_at",
            "last_accessed_at",
            "last_operation_at",
        ):
            value = getattr(self, name)
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ValueError(f"{name} must be timezone-aware")
        for name in (
            "reference_id",
            "owner_user_id",
            "resource_type",
            "source_profile_id",
            "external_resource_id",
            "display_label",
        ):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ValueError(f"{name} must be a non-empty string")
        if self.resource_type not in {"GMAIL_DRAFT", "GMAIL_THREAD"}:
            raise ValueError("resource_type must be GMAIL_DRAFT or GMAIL_THREAD")

    def to_dict(self) -> dict[str, Any]:
        return {
            "reference_id": self.reference_id,
            "owner_user_id": self.owner_user_id,
            "resource_type": self.resource_type,
            "source_profile_id": self.source_profile_id,
            "external_system": self.external_system,
            "external_resource_id": self.external_resource_id,
            "thread_id": self.thread_id,
            "display_label": self.display_label,
            "subject": self.subject_snapshot,
            "subject_snapshot": self.subject_snapshot,
            "recipient_labels": list(self.recipient_labels),
            "state": self.state,
            "classification": self.classification,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "last_accessed_at": (
                self.last_accessed_at.isoformat() if self.last_accessed_at else None
            ),
            "last_operation_at": (
                self.last_operation_at.isoformat() if self.last_operation_at else None
            ),
            "last_operation_type": self.last_operation_type,
        }


@dataclass(frozen=True, slots=True)
class MailOperation:
    operation_id: str
    operation_type: str
    status: str
    reference_id: str | None = None
    external_event_id: str | None = None
    result_json: str | None = None
    error_code: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


MailDraft = ExternalMailResource
MailCandidate = MailReference
