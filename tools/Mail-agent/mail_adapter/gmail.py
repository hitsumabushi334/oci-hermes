"""MailProvider backed by the Hermes 0.22.4 Gmail connector.

This adapter does not speak Gmail API or hold OAuth tokens. It describes and
executes ``connectors__gmail__*`` names through Hermes' tool gateway. Tests
inject a fake transport; production uses ``tools.connectors.gateway.bridge``
and ``tools.connectors.dispatch``.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from .hermes_names import (
    GMAIL_COMPOSED_NAMES,
    GMAIL_CONNECTOR,
    format_connector_name,
    parse_connector_name,
    vendor_slug_candidates,
)
from .protocol import ExternalMailResource, ProviderOutcomeUnknown


class HermesGmailError(RuntimeError):
    """The Hermes Gmail connector is unavailable or returned a structured error."""


DescribeFn = Callable[[list[str]], Mapping[str, Any]]
ExecuteFn = Callable[[str, Mapping[str, Any]], Mapping[str, Any] | str]


def _default_describe(names: list[str]) -> Mapping[str, Any]:
    try:
        from tools.connectors.gateway.bridge import connector_describe
    except ImportError as exc:
        raise HermesGmailError(
            "Hermes tool gateway is not installed; cannot describe Gmail connector tools"
        ) from exc
    leg = connector_describe(names)
    payload = getattr(leg, "payload", None)
    tools = payload.get("tools") if isinstance(payload, Mapping) else None
    if not isinstance(tools, Mapping) or not tools:
        failure = getattr(leg, "failure", None)
        detail = f": {failure}" if failure else ""
        raise HermesGmailError(
            "Hermes Gmail connector schemas are unavailable "
            f"(gateway dark, signed out, or manage_connections missing){detail}"
        )
    return tools


def _default_execute(name: str, arguments: Mapping[str, Any]) -> Mapping[str, Any] | str:
    try:
        from tools.connectors.dispatch import dispatch_connector_call
    except ImportError as exc:
        raise HermesGmailError(
            "Hermes connector dispatcher is not installed; cannot execute Gmail tools"
        ) from exc
    payload = dispatch_connector_call(name, dict(arguments), tool_call_id="secretary-mail")
    if isinstance(payload, str):
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError as decode_error:
            raise HermesGmailError("Gmail connector returned non-JSON") from decode_error
        return parsed
    if isinstance(payload, Mapping):
        return payload
    raise HermesGmailError("Gmail connector returned an invalid payload")


class HermesGmailProvider:
    """Translate MailProvider operations to Hermes Gmail connector tools."""

    def __init__(
        self,
        *,
        describe: DescribeFn | None = None,
        execute: ExecuteFn | None = None,
    ) -> None:
        self._describe = describe or _default_describe
        self._execute = execute or _default_execute
        self._schemas: dict[str, Mapping[str, Any]] | None = None

    def schemas(self) -> dict[str, Mapping[str, Any]]:
        if self._schemas is None:
            described = self._describe(list(GMAIL_COMPOSED_NAMES))
            schemas: dict[str, Mapping[str, Any]] = {}
            for name, schema in described.items():
                parsed = parse_connector_name(name)
                if parsed is None or parsed.connector != GMAIL_CONNECTOR:
                    continue
                if not isinstance(schema, Mapping):
                    continue
                schemas[parsed.raw] = schema
            if "connectors__gmail__CREATE_EMAIL_DRAFT" not in schemas:
                raise HermesGmailError(
                    "Hermes Gmail connector is missing CREATE_EMAIL_DRAFT; "
                    "Mail Bot cannot create drafts"
                )
            if "connectors__gmail__SEND_EMAIL" not in schemas:
                raise HermesGmailError(
                    "Hermes Gmail connector is missing SEND_EMAIL; Mail Bot cannot send"
                )
            self._schemas = schemas
        return self._schemas

    def available_tools(self) -> set[str]:
        return set(self.schemas())

    def list_recent(
        self, *, owner_user_id: str, limit: int = 20, query: str | None = None
    ) -> list[ExternalMailResource]:
        name = self._require_any(
            "connectors__gmail__FETCH_EMAILS",
            "connectors__gmail__LIST_DRAFTS",
        )
        payload = self._call(
            name,
            {"query": query or "", "max_results": max(1, min(int(limit), 100))},
        )
        items = _as_list(payload)
        return [
            resource
            for item in items
            if (resource := self._resource(item, owner_user_id)) is not None
        ][: max(1, min(int(limit), 100))]

    def get_resource(
        self, *, owner_user_id: str, resource_id: str
    ) -> ExternalMailResource | None:
        if not resource_id.strip():
            return None
        name = self._require_any(
            "connectors__gmail__GET_MESSAGE",
            "connectors__gmail__GET_DRAFT",
            "connectors__gmail__FETCH_EMAILS",
        )
        payload = self._call(
            name,
            {"message_id": resource_id, "id": resource_id, "draft_id": resource_id},
        )
        if _is_empty(payload):
            return None
        item = payload
        if isinstance(payload, Mapping):
            nested = payload.get("message") or payload.get("draft") or payload.get("email")
            if isinstance(nested, Mapping):
                item = nested
        return self._resource(item, owner_user_id)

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
        payload = self._call(
            "connectors__gmail__CREATE_EMAIL_DRAFT",
            {
                "to": list(to),
                "cc": list(cc),
                "bcc": list(bcc),
                "subject": subject,
                "body": body,
            },
        )
        resource = self._resource(payload, owner_user_id, default_type="GMAIL_DRAFT")
        if resource is None:
            raise ProviderOutcomeUnknown("Gmail CREATE_EMAIL_DRAFT returned no identity")
        return resource

    def send(self, resource: ExternalMailResource) -> ExternalMailResource:
        arguments: dict[str, Any] = {
            "draft_id": resource.resource_id,
            "message_id": resource.resource_id,
            "id": resource.resource_id,
            "to": list(resource.to),
            "cc": list(resource.cc),
            "bcc": list(resource.bcc),
            "subject": resource.subject,
        }
        if resource.body:
            arguments["body"] = resource.body
        payload = self._call("connectors__gmail__SEND_EMAIL", arguments)
        sent = self._resource(payload, resource.owner_user_id, default_type="GMAIL_THREAD")
        if sent is None:
            raise ProviderOutcomeUnknown("Gmail SEND_EMAIL returned no identity")
        return sent

    def delete(self, resource: ExternalMailResource) -> None:
        raise HermesGmailError("mail delete is disabled")

    def _require_any(self, *composed: str) -> str:
        available = self.available_tools()
        for name in composed:
            if name in available:
                return name
        raise HermesGmailError(
            "Hermes Gmail connector is missing required tools: " + ", ".join(composed)
        )

    def _call(self, name: str, arguments: Mapping[str, Any]) -> Any:
        parsed = parse_connector_name(name)
        if parsed is None or parsed.connector != GMAIL_CONNECTOR:
            raise HermesGmailError(f"refusing non-gmail connector name: {name}")
        # Touch schemas so a dark gateway fails before a write.
        if name not in self.available_tools() and name not in {
            "connectors__gmail__CREATE_EMAIL_DRAFT",
            "connectors__gmail__SEND_EMAIL",
        }:
            raise HermesGmailError(f"Gmail connector tool is not described: {name}")
        raw = self._execute(name, dict(arguments))
        return _unwrap_result(raw)

    def _resource(
        self,
        payload: Any,
        owner_user_id: str,
        *,
        default_type: str = "GMAIL_THREAD",
    ) -> ExternalMailResource | None:
        if not isinstance(payload, Mapping):
            return None
        identity = _identity(payload)
        if not identity:
            return None
        resource_type = str(payload.get("resource_type") or default_type)
        if "draft" in resource_type.casefold() or str(payload.get("state", "")).upper() == "DRAFT":
            resource_type = "GMAIL_DRAFT"
        elif resource_type not in {"GMAIL_DRAFT", "GMAIL_THREAD"}:
            resource_type = default_type
        to = _addresses(payload.get("to") or payload.get("recipients"))
        subject = str(payload.get("subject") or payload.get("title") or "Gmail item").strip()
        state = str(payload.get("state") or ("DRAFT" if resource_type == "GMAIL_DRAFT" else "SENT"))
        thread_id = payload.get("thread_id") or payload.get("threadId")
        return ExternalMailResource(
            resource_id=identity,
            resource_type=resource_type,
            owner_user_id=owner_user_id,
            thread_id=str(thread_id) if thread_id else None,
            to=to,
            cc=_addresses(payload.get("cc")),
            bcc=_addresses(payload.get("bcc")),
            subject=subject or "Gmail item",
            state=state,
            created_at=_timestamp(payload.get("created_at")),
            updated_at=_timestamp(payload.get("updated_at") or payload.get("internalDate")),
            body="",
        )


def _unwrap_result(raw: Mapping[str, Any] | str) -> Any:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HermesGmailError("Gmail connector returned non-JSON") from exc
    if not isinstance(raw, Mapping):
        raise HermesGmailError("Gmail connector returned an invalid payload")
    if raw.get("error"):
        error = raw["error"]
        message = error.get("message") if isinstance(error, Mapping) else str(error)
        raise HermesGmailError(message or "Gmail connector error")
    if "response" in raw:
        return raw["response"]
    return raw


def _as_list(payload: Any) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, Mapping):
        for key in ("messages", "emails", "drafts", "items", "results"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return [payload] if payload else []


def _is_empty(payload: Any) -> bool:
    return payload in (None, {}, [], "")


def _identity(payload: Mapping[str, Any]) -> str:
    for key in (
        "draft_id",
        "message_id",
        "id",
        "messageId",
        "draftId",
        "external_resource_id",
        "resource_id",
    ):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        nested = payload.get("message") if key == "id" else None
        if isinstance(nested, Mapping):
            nested_id = nested.get("id")
            if isinstance(nested_id, str) and nested_id.strip():
                return nested_id.strip()
    return ""


def _addresses(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,) if value.strip() else ()
    if isinstance(value, (list, tuple)):
        return tuple(str(item).strip() for item in value if str(item).strip())
    return ()


def _timestamp(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return datetime.now(UTC)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return datetime.now(UTC)


# Re-export codec helpers so tests can pin composed names without a second import.
gmail_composed = format_connector_name
gmail_vendor_slugs = vendor_slug_candidates
