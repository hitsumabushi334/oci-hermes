"""Hermes 0.22.4 connector name codec.

Pinned evidence: NousResearch/hermes-agent tag v0.22.4
``tools/connectors/gateway/names.py`` (commit 4d04303818b61bf3aa09278af48356315515965b).

Remote Gmail tools are never local registry names. The model and oci-hermes
address them as ``connectors__gmail__<TOOL>``. Composition strips a repeated
``GMAIL_`` toolkit prefix; wire recovery prefers ``GMAIL_<TOOL>`` then the
literal slug.
"""

from __future__ import annotations

from dataclasses import dataclass

CONNECTOR_NAME_PREFIX = "connectors__"
GMAIL_CONNECTOR = "gmail"


@dataclass(frozen=True, slots=True)
class ConnectorName:
    raw: str
    connector: str
    tool: str


def parse_connector_name(name: object) -> ConnectorName | None:
    if not isinstance(name, str):
        return None
    parts = name.split("__", 2)
    if len(parts) != 3:
        return None
    prefix, connector, tool = parts
    if prefix != "connectors" or not connector or not tool:
        return None
    return ConnectorName(raw=name, connector=connector, tool=tool)


def format_connector_name(connector: str, tool: str) -> str:
    prefix = f"{connector.upper()}_"
    if tool.startswith(prefix):
        tool = tool[len(prefix) :]
    return f"{CONNECTOR_NAME_PREFIX}{connector}__{tool}"


def vendor_slug_candidates(connector: str, tool: str) -> tuple[str, ...]:
    return (f"{connector.upper()}_{tool}", tool)


def gmail_tool_name(vendor_or_short: str) -> str:
    """Compose the model-facing Gmail connector name for a vendor slug."""
    return format_connector_name(GMAIL_CONNECTOR, vendor_or_short)


# Tool slugs verified against v2026.9.11 tests, plus list/read names used by
# the MailProvider mapping. Describe() selects which of these the gateway has.
GMAIL_TOOL_SLUGS: tuple[str, ...] = (
    "GMAIL_CREATE_EMAIL_DRAFT",
    "GMAIL_SEND_EMAIL",
    "GMAIL_FETCH_EMAILS",
    "GMAIL_GET_MESSAGE",
    "GMAIL_GET_PROFILE",
    "GMAIL_FETCH_PROFILE",
    "GMAIL_LIST_DRAFTS",
    "GMAIL_GET_DRAFT",
)

GMAIL_COMPOSED_NAMES: tuple[str, ...] = tuple(
    gmail_tool_name(slug) for slug in GMAIL_TOOL_SLUGS
)
