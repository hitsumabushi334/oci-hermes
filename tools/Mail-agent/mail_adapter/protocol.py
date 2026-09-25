from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol


class ProviderOutcomeUnknown(RuntimeError):
    """The provider may have applied a side effect but its result is unknown."""


@dataclass(frozen=True, slots=True)
class ExternalMailResource:
    """Provider-side mail identity; body is intentionally provider-local."""

    resource_id: str
    resource_type: str = "GMAIL_DRAFT"
    owner_user_id: str = ""
    thread_id: str | None = None
    to: tuple[str, ...] = ()
    cc: tuple[str, ...] = ()
    bcc: tuple[str, ...] = ()
    subject: str = ""
    state: str = "DRAFT"
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    # The fake provider keeps body only to emulate Gmail. Domain repositories do not.
    body: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        for name in ("created_at", "updated_at"):
            value = getattr(self, name)
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{name} must be timezone-aware")
        if not self.resource_id.strip() or not self.owner_user_id.strip():
            raise ValueError("resource_id and owner_user_id are required")
        if not self.subject.strip():
            raise ValueError("subject must not be empty")

    @property
    def external_resource_id(self) -> str:
        return self.resource_id

    def identity_dict(self) -> dict[str, object]:
        """Return a body-free snapshot suitable for a reference or tool result."""
        return {
            "external_resource_id": self.resource_id,
            "resource_type": self.resource_type,
            "owner_user_id": self.owner_user_id,
            "thread_id": self.thread_id,
            "to": list(self.to),
            "cc": list(self.cc),
            "bcc": list(self.bcc),
            "subject": self.subject,
            "state": self.state,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


MailDraft = ExternalMailResource


class MailProvider(Protocol):
    def list_recent(
        self, *, owner_user_id: str, limit: int = 20, query: str | None = None
    ) -> list[ExternalMailResource]: ...

    def get_resource(
        self, *, owner_user_id: str, resource_id: str
    ) -> ExternalMailResource | None: ...

    def create_draft(
        self,
        *,
        owner_user_id: str,
        to: tuple[str, ...],
        cc: tuple[str, ...],
        bcc: tuple[str, ...],
        subject: str,
        body: str,
    ) -> ExternalMailResource: ...

    def send(self, resource: ExternalMailResource) -> ExternalMailResource: ...

    def delete(self, resource: ExternalMailResource) -> None: ...
