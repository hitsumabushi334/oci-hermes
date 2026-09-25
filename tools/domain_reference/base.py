from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Mapping


def utc_now() -> datetime:
    return datetime.now(UTC)


def require_aware(value: datetime, field_name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class DomainReference:
    """Minimal cross-profile resource identity stored by a domain tool."""

    reference_id: str
    owner_user_id: str
    resource_type: str
    source_profile_id: str
    external_resource_id: str
    display_label: str
    state: str = "active"
    classification: str = "internal"
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    last_accessed_at: datetime | None = None
    last_operation_at: datetime | None = None
    last_operation_type: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("created_at", "updated_at", "last_accessed_at", "last_operation_at"):
            value = getattr(self, name)
            if value is not None:
                require_aware(value, name)
        if not all(
            isinstance(value, str) and value.strip()
            for value in (
                self.reference_id,
                self.owner_user_id,
                self.resource_type,
                self.source_profile_id,
                self.external_resource_id,
                self.display_label,
            )
        ):
            raise ValueError("reference identity fields must be non-empty strings")


Reference = DomainReference


@dataclass(frozen=True, slots=True)
class ReferenceResolution:
    """Result of resolving a natural-language or recent-reference relation."""

    status: str
    selected: DomainReference | None = None
    candidates: tuple[DomainReference, ...] = ()
    reason: str | None = None

    @property
    def reference_id(self) -> str | None:
        return self.selected.reference_id if self.selected else None

    def to_dict(self) -> dict[str, Any]:
        def serialize(reference: DomainReference) -> dict[str, Any]:
            result = {
                "reference_id": reference.reference_id,
                "owner_user_id": reference.owner_user_id,
                "resource_type": reference.resource_type,
                "source_profile_id": reference.source_profile_id,
                "external_resource_id": reference.external_resource_id,
                "display_label": reference.display_label,
                "state": reference.state,
                "classification": reference.classification,
                "created_at": reference.created_at.isoformat(),
                "updated_at": reference.updated_at.isoformat(),
                "last_accessed_at": (
                    reference.last_accessed_at.isoformat()
                    if reference.last_accessed_at
                    else None
                ),
                "last_operation_at": (
                    reference.last_operation_at.isoformat()
                    if reference.last_operation_at
                    else None
                ),
                "last_operation_type": reference.last_operation_type,
                "metadata": dict(reference.metadata),
            }
            return result

        return {
            "status": self.status,
            "selected_reference_id": self.reference_id,
            "reference": serialize(self.selected) if self.selected else None,
            "candidates": [serialize(item) for item in self.candidates],
            "reason": self.reason,
        }
    @property
    def selected_reference_id(self) -> str | None:
        return self.reference_id

    @property
    def items(self) -> tuple[DomainReference, ...]:
        return self.candidates

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)


Candidate = DomainReference
Resolution = ReferenceResolution
ReferenceRecord = DomainReference
ReferenceCandidate = DomainReference
