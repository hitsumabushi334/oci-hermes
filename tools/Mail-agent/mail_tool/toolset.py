from __future__ import annotations

from .service import MailService

TOOL_NAMES = (
    "mail_list_recent",
    "mail_get",
    "mail_draft_create",
    "mail_send",
    "mail_delete",
    "mail_resolve_reference",
)


class MailToolset:
    """Stable agent-facing names over MailService."""

    def __init__(self, service: MailService) -> None:
        self.service = service

    def invoke(self, name: str, arguments: dict[str, object]) -> dict[str, object]:
        if name not in TOOL_NAMES:
            raise ValueError(f"unknown mail tool: {name}")
        args = dict(arguments)
        owner_user_id = args.pop("owner_user_id", None)
        if not isinstance(owner_user_id, str):
            raise ValueError("owner_user_id is required")
        if name == "mail_list_recent":
            return self.service.list_recent(
                owner_user_id=owner_user_id,
                query=_optional_str(args.get("query")),
                limit=_int_arg(args.get("limit"), 20, maximum=100),
            )
        if name == "mail_get":
            return self.service.get_resource(
                owner_user_id=owner_user_id,
                reference_id=_optional_str(args.get("reference_id")),
                external_resource_id=_optional_str(args.get("external_resource_id")),
            )
        if name == "mail_draft_create":
            return self.service.draft_create(
                owner_user_id=owner_user_id,
                to=_sequence_arg(args.get("to"), "to"),
                cc=_sequence_arg(args.get("cc", ()), "cc"),
                bcc=_sequence_arg(args.get("bcc", ()), "bcc"),
                subject=args.get("subject"),
                body=args.get("body"),
                operation_id=_optional_str(args.get("operation_id")),
                classification=_optional_str(args.get("classification")) or "INTERNAL",
            )
        if name == "mail_send":
            return self.service.send(
                owner_user_id=owner_user_id,
                reference_id=_required_str(args.get("reference_id"), "reference_id"),
                operation_id=_optional_str(args.get("operation_id")),
                approved=bool(args.get("approved", False)),
            )
        if name == "mail_delete":
            return self.service.delete(
                owner_user_id=owner_user_id,
                reference_id=_required_str(args.get("reference_id"), "reference_id"),
            )
        return self.service.resolve_reference(
            owner_user_id=owner_user_id,
            expression=_required_str(args.get("expression"), "expression"),
            reference_id=_optional_str(args.get("reference_id")),
            limit=_int_arg(args.get("limit"), 5, maximum=5),
        )


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("value must be a string")
    return value


def _required_str(value: object, field: str) -> str:
    result = _optional_str(value)
    if not result or not result.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return result.strip()


def _sequence_arg(value: object, field: str) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field} must be an array of strings")
    if not all(isinstance(item, str) for item in value):
        raise ValueError(f"{field} must be an array of strings")
    return tuple(value)


def _int_arg(value: object, default: int, *, maximum: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("limit must be an integer")
    return max(1, min(value, maximum))
