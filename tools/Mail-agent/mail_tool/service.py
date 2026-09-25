from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Iterable
from uuid import uuid4

from mail_adapter.protocol import ExternalMailResource, MailProvider, ProviderOutcomeUnknown

from .models import MailReference
from .repository import MailRepository


class MailService:
    """Compose provider operations with body-free local mail references."""

    def __init__(self, *, provider: MailProvider, references: MailRepository) -> None:
        self.provider = provider
        self.references = references

    def list_recent(
        self,
        *,
        owner_user_id: str,
        query: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        _require_owner(owner_user_id)
        candidates = self.references.list_recent(
            owner_user_id=owner_user_id,
            query=query,
            limit=limit,
        )
        # Reconcile current provider identities where available, without copying body.
        items: list[dict[str, Any]] = []
        for reference in candidates:
            latest = self.provider.get_resource(
                owner_user_id=owner_user_id,
                resource_id=reference.external_resource_id,
            )
            if latest is None:
                item = reference.to_dict()
                item["warning"] = "external_state_not_found_for_reference"
            else:
                item = self._resource_snapshot(latest, reference_id=reference.reference_id)
            items.append(item)
        return {
            "status": "completed",
            "items": items,
            "count": len(items),
            "warnings": sorted(
                {
                    item["warning"] for item in items if "warning" in item
                }
            ),
        }

    def get_resource(
        self,
        *,
        owner_user_id: str,
        reference_id: str | None = None,
        external_resource_id: str | None = None,
    ) -> dict[str, Any]:
        _require_owner(owner_user_id)
        reference = self.references.get_reference(reference_id) if reference_id else None
        resource_id = external_resource_id or (
            reference.external_resource_id if reference else None
        )
        if not resource_id:
            return {"status": "not_found", "error": "mail resource is not specified"}
        resource = self.provider.get_resource(
            owner_user_id=owner_user_id, resource_id=resource_id
        )
        if resource is None:
            return {"status": "not_found", "error": "mail resource not found"}
        return {
            "status": "completed",
            "item": self._resource_snapshot(
                resource, reference_id=reference.reference_id if reference else None
            ),
        }

    def draft_create(
        self,
        *,
        owner_user_id: str,
        to: Iterable[str],
        subject: str,
        body: str,
        cc: Iterable[str] = (),
        bcc: Iterable[str] = (),
        operation_id: str | None = None,
        classification: str = "INTERNAL",
    ) -> dict[str, Any]:
        _require_owner(owner_user_id)
        recipients = _recipients(to, "to")
        cc_values = _recipients(cc, "cc", allow_empty=True)
        bcc_values = _recipients(bcc, "bcc", allow_empty=True)
        subject = _required_text(subject, "subject")
        if not isinstance(body, str):
            raise ValueError("body must be a string")
        operation = operation_id or f"mail-create-{uuid4().hex}"
        previous = self.references.get_operation(operation)
        if previous and previous.result_json:
            return self.references.decode_operation_result(previous) or {
                "status": previous.status,
                "operation_id": operation,
            }
        self.references.save_operation(
            operation_id=operation, operation_type="CREATE_DRAFT", status="STARTED"
        )
        try:
            external = self.provider.create_draft(
                owner_user_id=owner_user_id,
                to=recipients,
                cc=cc_values,
                bcc=bcc_values,
                subject=subject,
                body=body,
            )
        except ProviderOutcomeUnknown:
            result = {
                "status": "reconciliation_required",
                "operation_id": operation,
                "warnings": ["provider_outcome_unknown"],
            }
            self.references.save_operation(
                operation_id=operation,
                operation_type="CREATE_DRAFT",
                status=result["status"],
                result=result,
                error_code="provider_outcome_unknown",
            )
            return result
        except Exception as exc:  # noqa: BLE001 - provider boundary
            result = {
                "status": "retryable",
                "operation_id": operation,
                "warnings": [type(exc).__name__],
            }
            self.references.save_operation(
                operation_id=operation,
                operation_type="CREATE_DRAFT",
                status=result["status"],
                result=result,
                error_code=type(exc).__name__,
            )
            return result

        now = datetime.now(UTC)
        reference_id = f"ref_gmail_draft_{uuid4().hex}"
        reference = self._reference_from_external(
            external,
            reference_id=reference_id,
            owner_user_id=owner_user_id,
            source_profile_id="mail",
            classification=classification,
            operation_type="CREATE",
            operation_at=now,
        )
        self.references.upsert_reference(reference)
        result = {
            "status": "completed",
            "operation_id": operation,
            "reference_id": reference.reference_id,
            "external_resource_id": reference.external_resource_id,
            "item": self._resource_snapshot(external, reference_id=reference.reference_id),
        }
        self.references.save_operation(
            operation_id=operation,
            operation_type="CREATE_DRAFT",
            status="COMPLETED",
            result=result,
            reference_id=reference.reference_id,
            external_event_id=reference.external_resource_id,
        )
        return result

    def resolve_reference(
        self,
        *,
        owner_user_id: str,
        expression: str,
        reference_id: str | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        _require_owner(owner_user_id)
        if reference_id:
            selected = self.references.get_reference(reference_id)
            if selected is None or selected.owner_user_id != owner_user_id:
                return {"status": "not_found", "selected_reference_id": None, "candidates": []}
            return {
                "status": "resolved",
                "selected_reference_id": selected.reference_id,
                "candidates": [selected.to_dict()],
            }
        expression = _required_text(expression, "expression")
        if expression.casefold() in {"recent", "latest", "last", "さっき", "直前"}:
            candidates = self.references.list_recent(
                owner_user_id=owner_user_id, limit=1
            )
        else:
            candidates = self.references.search(
                owner_user_id=owner_user_id, expression=expression, limit=limit
            )
        snapshots = [candidate.to_dict() for candidate in candidates]
        if not candidates:
            return {"status": "not_found", "selected_reference_id": None, "candidates": []}
        if len(candidates) > 1:
            return {
                "status": "ambiguous",
                "selected_reference_id": None,
                "candidates": snapshots[:5],
            }
        return {
            "status": "resolved",
            "selected_reference_id": candidates[0].reference_id,
            "candidates": snapshots,
        }

    def send(
        self,
        *,
        owner_user_id: str,
        reference_id: str,
        operation_id: str | None = None,
        approved: bool = False,
    ) -> dict[str, Any]:
        _require_owner(owner_user_id)
        if not approved:
            return {"status": "approval_required", "reference_id": reference_id}
        reference = self.references.get_reference(reference_id)
        if reference is None or reference.owner_user_id != owner_user_id:
            return {"status": "not_found", "error": "mail reference not found"}
        operation = operation_id or f"mail-send-{uuid4().hex}"
        previous = self.references.get_operation(operation)
        if previous and previous.result_json:
            return self.references.decode_operation_result(previous) or {
                "status": previous.status,
                "operation_id": operation,
            }
        self.references.save_operation(
            operation_id=operation, operation_type="SEND", status="STARTED"
        )
        resource = self.provider.get_resource(
            owner_user_id=owner_user_id,
            resource_id=reference.external_resource_id,
        )
        if resource is None:
            result = {"status": "reconciliation_required", "operation_id": operation}
        else:
            try:
                sent = self.provider.send(resource)
                now = datetime.now(UTC)
                sent_reference = self._reference_from_external(
                    sent,
                    reference_id=reference.reference_id,
                    owner_user_id=owner_user_id,
                    source_profile_id="mail",
                    classification=reference.classification,
                    operation_type="SEND",
                    operation_at=now,
                )
                self.references.upsert_reference(sent_reference)
                result = {
                    "status": "completed",
                    "operation_id": operation,
                    "reference_id": reference.reference_id,
                    "item": self._resource_snapshot(
                        sent, reference_id=reference.reference_id
                    ),
                }
            except ProviderOutcomeUnknown:
                result = {
                    "status": "reconciliation_required",
                    "operation_id": operation,
                    "warnings": ["provider_outcome_unknown"],
                }
            except Exception as exc:  # noqa: BLE001 - provider boundary
                result = {
                    "status": "retryable",
                    "operation_id": operation,
                    "warnings": [type(exc).__name__],
                }
        self.references.save_operation(
            operation_id=operation,
            operation_type="SEND",
            status=str(result["status"]).upper(),
            result=result,
            reference_id=reference_id,
            external_event_id=reference.external_resource_id,
        )
        return result
    # Compatibility names used by domain callers; both retain the same
    # body-free/idempotent semantics.
    create_draft = draft_create
    resolve = resolve_reference

    def delete(self, *, owner_user_id: str, reference_id: str) -> dict[str, Any]:
        # Mail delete is denied by the profile policy; references remain auditable.
        _require_owner(owner_user_id)
        return {"status": "denied", "error": "mail delete is disabled"}

    @staticmethod
    def _reference_from_external(
        external: ExternalMailResource,
        *,
        reference_id: str,
        owner_user_id: str,
        source_profile_id: str,
        classification: str,
        operation_type: str,
        operation_at: datetime,
    ) -> MailReference:
        recipients = tuple(dict.fromkeys((*external.to, *external.cc, *external.bcc)))
        return MailReference(
            reference_id=reference_id,
            owner_user_id=owner_user_id,
            resource_type=external.resource_type,
            source_profile_id=source_profile_id,
            external_system="GMAIL",
            external_resource_id=external.resource_id,
            thread_id=external.thread_id,
            display_label=external.subject,
            subject_snapshot=external.subject,
            recipient_labels=recipients,
            state="ACTIVE" if external.state != "DELETED" else "DELETED",
            classification=classification,
            created_at=external.created_at,
            updated_at=external.updated_at,
            last_operation_at=operation_at,
            last_operation_type=operation_type,
            metadata={"provider_state": external.state},
        )

    @staticmethod
    def _resource_snapshot(
        resource: ExternalMailResource, *, reference_id: str | None
    ) -> dict[str, Any]:
        result = resource.identity_dict()
        result["reference_id"] = reference_id
        return result


def _required_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _require_owner(value: object) -> str:
    return _required_text(value, "owner_user_id")


def _recipients(
    values: Iterable[str] | str, field: str, *, allow_empty: bool = False
) -> tuple[str, ...]:
    if isinstance(values, str):
        values = (values,)
    try:
        result = tuple(_required_text(value, field) for value in values)
    except TypeError as exc:
        raise ValueError(f"{field} must be a list of addresses") from exc
    if not allow_empty and not result:
        raise ValueError("to must contain at least one recipient")
    if len(result) > 100:
        raise ValueError(f"{field} has too many recipients")
    return tuple(dict.fromkeys(result))
