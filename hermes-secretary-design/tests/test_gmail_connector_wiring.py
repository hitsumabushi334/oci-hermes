from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parents[2]
MAIL_ROOT = REPO_ROOT / "tools" / "Mail-agent"
sys.path.insert(0, str(MAIL_ROOT))

from mail_adapter.gmail import HermesGmailError, HermesGmailProvider
from mail_adapter.hermes_names import (
    GMAIL_COMPOSED_NAMES,
    format_connector_name,
    vendor_slug_candidates,
)
from mail_tool.repository import MailRepository
from mail_tool.service import MailService


PINNED_CREATE = "connectors__gmail__CREATE_EMAIL_DRAFT"
PINNED_SEND = "connectors__gmail__SEND_EMAIL"
PINNED_FETCH = "connectors__gmail__FETCH_EMAILS"
PINNED_GET = "connectors__gmail__GET_MESSAGE"


def _schemas() -> dict[str, dict[str, object]]:
    return {
        PINNED_CREATE: {
            "description": "Create a Gmail draft",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "array"},
                    "subject": {"type": "string"},
                    "body": {"type": "string"},
                },
            },
        },
        PINNED_SEND: {
            "description": "Send a Gmail message",
            "parameters": {
                "type": "object",
                "properties": {"draft_id": {"type": "string"}, "to": {"type": "string"}},
            },
        },
        PINNED_FETCH: {
            "description": "List Gmail messages",
            "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
        },
        PINNED_GET: {
            "description": "Get one Gmail message",
            "parameters": {"type": "object", "properties": {"message_id": {"type": "string"}}},
        },
        "connectors__gmail__GET_PROFILE": {
            "description": "Gmail profile",
            "parameters": {"type": "object", "properties": {}},
        },
    }


class RecordingGateway:
    def __init__(self) -> None:
        self.described: list[list[str]] = []
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.drafts: dict[str, dict[str, object]] = {}

    def describe(self, names: list[str]) -> dict[str, dict[str, object]]:
        self.described.append(list(names))
        return {name: schema for name, schema in _schemas().items() if name in names}

    def execute(self, name: str, arguments: dict[str, object]) -> dict[str, object]:
        self.calls.append((name, dict(arguments)))
        if name == PINNED_CREATE:
            draft_id = "draft-1"
            self.drafts[draft_id] = {
                "id": draft_id,
                "subject": arguments.get("subject"),
                "to": arguments.get("to"),
                "state": "DRAFT",
                "resource_type": "GMAIL_DRAFT",
            }
            return {"response": self.drafts[draft_id]}
        if name == PINNED_SEND:
            return {
                "response": {
                    "id": "msg-1",
                    "threadId": "thread-1",
                    "subject": "Release notes",
                    "to": ["alice@example.test"],
                    "state": "SENT",
                }
            }
        if name == PINNED_FETCH:
            return {
                "response": {
                    "messages": [
                        {
                            "id": "draft-1",
                            "subject": "Release notes",
                            "to": ["alice@example.test"],
                            "state": "DRAFT",
                        }
                    ]
                }
            }
        if name == PINNED_GET:
            return {
                "response": {
                    "id": arguments.get("message_id") or arguments.get("id"),
                    "subject": "Release notes",
                    "to": ["alice@example.test"],
                    "state": "DRAFT",
                    "body": "must not be copied into domain db",
                }
            }
        raise HermesGmailError(f"unexpected {name}")


def test_composed_names_match_hermes_0_21_2_codec() -> None:
    assert format_connector_name("gmail", "GMAIL_CREATE_EMAIL_DRAFT") == PINNED_CREATE
    assert format_connector_name("gmail", "GMAIL_SEND_EMAIL") == PINNED_SEND
    assert vendor_slug_candidates("gmail", "CREATE_EMAIL_DRAFT") == (
        "GMAIL_CREATE_EMAIL_DRAFT",
        "CREATE_EMAIL_DRAFT",
    )
    assert PINNED_CREATE in GMAIL_COMPOSED_NAMES
    assert PINNED_SEND in GMAIL_COMPOSED_NAMES


def test_gmail_provider_describes_and_executes_connector_tools() -> None:
    gateway = RecordingGateway()
    provider = HermesGmailProvider(describe=gateway.describe, execute=gateway.execute)

    assert PINNED_CREATE in provider.available_tools()
    assert PINNED_SEND in provider.available_tools()
    assert gateway.described[0] == list(GMAIL_COMPOSED_NAMES)

    draft = provider.create_draft(
        owner_user_id="user-1",
        to=("alice@example.test",),
        cc=(),
        bcc=(),
        subject="Release notes",
        body="secret body stays on Gmail",
    )
    assert draft.resource_id == "draft-1"
    assert draft.body == ""
    assert gateway.calls[0][0] == PINNED_CREATE
    assert gateway.calls[0][1]["body"] == "secret body stays on Gmail"

    listed = provider.list_recent(owner_user_id="user-1", query="newer_than:1d")
    assert listed[0].subject == "Release notes"
    assert listed[0].body == ""
    assert gateway.calls[1][0] == PINNED_FETCH


def test_mail_service_over_gmail_connector_does_not_store_bodies(tmp_path) -> None:
    gateway = RecordingGateway()
    service = MailService(
        provider=HermesGmailProvider(describe=gateway.describe, execute=gateway.execute),
        references=MailRepository(tmp_path / "mail.db"),
    )
    created = service.draft_create(
        owner_user_id="user-1",
        to=("alice@example.test",),
        subject="Release notes",
        body="secret body must not be persisted",
        operation_id="op-gmail-1",
    )
    assert created["status"] == "completed"
    assert "body" not in created
    assert "secret body" not in str(created)

    sent = service.send(
        owner_user_id="user-1",
        reference_id=created["reference_id"],
        approved=True,
        operation_id="op-gmail-send-1",
    )
    assert sent["status"] == "completed"
    assert gateway.calls[-1][0] == PINNED_SEND
    assert "secret body" not in str(sent)


def test_gmail_provider_fails_closed_without_draft_schema() -> None:
    def describe(_names: list[str]) -> dict[str, dict[str, object]]:
        return {PINNED_SEND: _schemas()[PINNED_SEND]}

    provider = HermesGmailProvider(describe=describe, execute=lambda *_: {})
    with pytest.raises(HermesGmailError, match="CREATE_EMAIL_DRAFT"):
        provider.available_tools()


def test_mail_plugin_gmail_provider_uses_injected_connector(monkeypatch, tmp_path) -> None:
    import importlib.util
    import json
    import types

    gateway = RecordingGateway()
    monkeypatch.setenv("MAIL_PROVIDER", "gmail")
    monkeypatch.setenv("MAIL_REFERENCE_DB", str(tmp_path / "plugin.db"))

    import mail_adapter.gmail as gmail_mod

    monkeypatch.setattr(
        gmail_mod,
        "HermesGmailProvider",
        lambda: HermesGmailProvider(describe=gateway.describe, execute=gateway.execute),
    )

    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **kwargs: json.dumps(data or kwargs)
    registry.tool_error = lambda message, **kwargs: json.dumps({"error": message, **kwargs})
    tools = types.ModuleType("tools")
    tools.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)

    spec = importlib.util.spec_from_file_location(
        "secretary_mail_gmail_plugin",
        REPO_ROOT / "hermes-secretary-design/plugins/secretary_mail/__init__.py",
    )
    assert spec and spec.loader
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    plugin.reset_mail_toolset()

    class Context:
        def __init__(self) -> None:
            self.entries: dict[str, dict] = {}

        def register_tool(self, **kwargs):
            self.entries[kwargs["name"]] = kwargs

    context = Context()
    plugin.set_caller_resolver(lambda _kwargs: "mail")
    plugin.register(context)
    result = json.loads(
        context.entries["mail_draft_create"]["handler"](
            {"to": ["alice@example.test"], "subject": "Subject", "body": "body"},
            session_id="session-1",
            task_id="task-1",
        )
    )
    assert result["status"] == "completed"
    assert gateway.calls[0][0] == PINNED_CREATE
    assert "body" not in result


def test_default_transport_uses_hermes_0_22_4_bridge_and_dispatch(monkeypatch) -> None:
    """Wire the production describe/execute defaults to official Hermes modules."""
    import json
    import sys
    import types

    described_names: list[list[str]] = []
    executed: list[tuple[str, dict[str, object], str]] = []

    def connector_describe(names):
        described_names.append(list(names))
        # Hermes 0.22.4 tools/connectors/gateway/bridge.py returns a ConnectorLeg.
        return types.SimpleNamespace(payload={"tools": _schemas()}, failure=None)

    def dispatch_connector_call(name, arguments, tool_call_id):
        executed.append((name, dict(arguments), tool_call_id))
        return json.dumps(
            {
                "response": {
                    "id": "draft-gateway-1",
                    "subject": arguments.get("subject"),
                    "to": arguments.get("to"),
                    "state": "DRAFT",
                    "resource_type": "GMAIL_DRAFT",
                }
            }
        )

    tools = types.ModuleType("tools")
    tools.__path__ = []
    connectors_pkg = types.ModuleType("tools.connectors")
    connectors_pkg.__path__ = []
    gateway_pkg = types.ModuleType("tools.connectors.gateway")
    gateway_pkg.__path__ = []
    bridge = types.ModuleType("tools.connectors.gateway.bridge")
    bridge.connector_describe = connector_describe
    dispatch = types.ModuleType("tools.connectors.dispatch")
    dispatch.dispatch_connector_call = dispatch_connector_call
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.connectors", connectors_pkg)
    monkeypatch.setitem(sys.modules, "tools.connectors.gateway", gateway_pkg)
    monkeypatch.setitem(sys.modules, "tools.connectors.gateway.bridge", bridge)
    monkeypatch.setitem(sys.modules, "tools.connectors.dispatch", dispatch)

    provider = HermesGmailProvider()
    assert PINNED_CREATE in provider.available_tools()
    assert described_names[0] == list(GMAIL_COMPOSED_NAMES)

    draft = provider.create_draft(
        owner_user_id="user-1",
        to=("alice@example.test",),
        cc=(),
        bcc=(),
        subject="Release notes",
        body="secret stays on the connector",
    )
    assert draft.resource_id == "draft-gateway-1"
    assert draft.body == ""
    assert executed[0][0] == PINNED_CREATE
    assert executed[0][2] == "secretary-mail"
    assert executed[0][1]["body"] == "secret stays on the connector"


def test_mail_profile_does_not_treat_gmail_connector_as_local_toolset() -> None:
    from runtime.config import RuntimeSettings, load_toolsets_doc, render_profile_configs

    catalog = load_toolsets_doc()["toolset_catalog"]
    gmail = catalog["gmail"]
    assert gmail["kind"] == "hermes_connector"
    assert gmail["connector"] == "gmail"
    assert PINNED_CREATE in gmail["tool_names"]
    assert PINNED_SEND in gmail["tool_names"]
    assert all(str(name).startswith("connectors__gmail__") for name in gmail["tool_names"])

    profiles = render_profile_configs(
        RuntimeSettings(
            discord_guild_id="guild-1",
            general_channel_id="general-1",
            calendar_channel_id="calendar-1",
        )
    )
    assert "secretary_mail" in profiles["mail"]["toolsets"]
    assert "gmail" not in profiles["mail"]["toolsets"]
    assert "gmail" not in profiles["general"]["toolsets"]


@pytest.mark.live
def test_live_hermes_gmail_connector_schemas_are_described() -> None:
    import os

    if os.getenv("HERMES_E2E", "").strip().lower() in {"", "0", "false", "no", "off"}:
        pytest.skip("HERMES_E2E is unset")
    try:
        from tools.connectors.gateway.bridge import connector_describe
        from tools.connectors.gateway.names import format_connector_name as official_format
    except ImportError as exc:
        pytest.fail(f"HERMES_E2E requires the pinned Hermes tool gateway: {exc}")

    assert official_format("gmail", "GMAIL_CREATE_EMAIL_DRAFT") == PINNED_CREATE
    assert official_format("gmail", "GMAIL_SEND_EMAIL") == PINNED_SEND
    described = connector_describe(list(GMAIL_COMPOSED_NAMES))
    tools = (getattr(described, "payload", None) or {}).get("tools")
    if not isinstance(tools, dict):
        pytest.fail("Hermes connector_describe did not return tools (gateway dark or unsigned)")
    missing = [name for name in (PINNED_CREATE, PINNED_SEND) if name not in tools]
    if missing:
        pytest.fail(
            "Hermes Gmail connector is missing required schemas: " + ", ".join(missing)
        )
