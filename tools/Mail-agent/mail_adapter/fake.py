from __future__ import annotations

from datetime import UTC, datetime
from typing import Iterable

from .protocol import ExternalMailResource, MailProvider, ProviderOutcomeUnknown


class FakeMailProvider(MailProvider):
    """In-memory Gmail-shaped provider used by deterministic contract tests."""

    def __init__(self) -> None:
        self._resources: dict[str, ExternalMailResource] = {}
        self._next_id = 1
        self.create_calls = 0
        self.send_calls = 0
        self.delete_calls = 0
        self.fail_next_create_with_unknown_outcome = False

    def seed_draft(
        self,
        *,
        owner_user_id: str,
        subject: str,
        to: Iterable[str] = (),
        cc: Iterable[str] = (),
        bcc: Iterable[str] = (),
        body: str = "",
        draft_id: str | None = None,
        thread_id: str | None = None,
    ) -> ExternalMailResource:
        resource = ExternalMailResource(
            resource_id=draft_id or self._new_id("draft"),
            resource_type="GMAIL_DRAFT",
            owner_user_id=owner_user_id,
            thread_id=thread_id,
            to=tuple(to),
            cc=tuple(cc),
            bcc=tuple(bcc),
            subject=subject,
            body=body,
        )
        self._resources[resource.resource_id] = resource
        return resource

    def seed_thread(
        self,
        *,
        owner_user_id: str,
        subject: str,
        to: Iterable[str] = (),
        thread_id: str | None = None,
    ) -> ExternalMailResource:
        resource = ExternalMailResource(
            resource_id=thread_id or self._new_id("thread"),
            resource_type="GMAIL_THREAD",
            owner_user_id=owner_user_id,
            thread_id=thread_id or self._new_id("thread"),
            to=tuple(to),
            subject=subject,
            state="ACTIVE",
        )
        self._resources[resource.resource_id] = resource
        return resource

    def list_recent(
        self, *, owner_user_id: str, limit: int = 20, query: str | None = None
    ) -> list[ExternalMailResource]:
        folded = query.casefold().strip() if query else ""
        resources = [
            resource
            for resource in self._resources.values()
            if resource.owner_user_id == owner_user_id
            and resource.state != "DELETED"
            and (
                not folded
                or folded in resource.subject.casefold()
                or folded in resource.resource_id.casefold()
                or any(folded in address.casefold() for address in resource.to)
            )
        ]
        resources.sort(key=lambda item: (item.updated_at, item.resource_id), reverse=True)
        return resources[: max(1, min(int(limit), 100))]

    def get_resource(
        self, *, owner_user_id: str, resource_id: str
    ) -> ExternalMailResource | None:
        resource = self._resources.get(resource_id)
        if resource is None or resource.owner_user_id != owner_user_id:
            return None
        if resource.state == "DELETED":
            return None
        return resource

    def create_draft(
        self,
        *,
        owner_user_id: str,
        to: tuple[str, ...],
        cc: tuple[str, ...],
        bcc: tuple[str, ...],
        subject: str,
        body: str,
    ) -> ExternalMailResource:
        self.create_calls += 1
        if self.fail_next_create_with_unknown_outcome:
            self.fail_next_create_with_unknown_outcome = False
            raise ProviderOutcomeUnknown("fake provider outcome unknown")
        return self.seed_draft(
            owner_user_id=owner_user_id,
            subject=subject,
            to=to,
            cc=cc,
            bcc=bcc,
            body=body,
        )

    def send(self, resource: ExternalMailResource) -> ExternalMailResource:
        self.send_calls += 1
        current = self._resources.get(resource.resource_id)
        if current is None:
            raise LookupError("mail resource not found")
        sent = ExternalMailResource(
            resource_id=current.resource_id,
            resource_type="GMAIL_THREAD",
            owner_user_id=current.owner_user_id,
            thread_id=current.thread_id or self._new_id("thread"),
            to=current.to,
            cc=current.cc,
            bcc=current.bcc,
            subject=current.subject,
            state="SENT",
            created_at=current.created_at,
            updated_at=datetime.now(UTC),
            body=current.body,
        )
        self._resources[sent.resource_id] = sent
        return sent

    def delete(self, resource: ExternalMailResource) -> None:
        self.delete_calls += 1
        current = self._resources.get(resource.resource_id)
        if current is not None:
            deleted = ExternalMailResource(
                resource_id=current.resource_id,
                resource_type=current.resource_type,
                owner_user_id=current.owner_user_id,
                thread_id=current.thread_id,
                to=current.to,
                cc=current.cc,
                bcc=current.bcc,
                subject=current.subject,
                state="DELETED",
                created_at=current.created_at,
                updated_at=datetime.now(UTC),
                body=current.body,
            )
            self._resources[resource.resource_id] = deleted

    def _new_id(self, prefix: str) -> str:
        resource_id = f"{prefix}-{self._next_id}"
        self._next_id += 1
        return resource_id
