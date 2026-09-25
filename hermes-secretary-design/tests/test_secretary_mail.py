from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).parents[2]
MAIL_ROOT = REPO_ROOT / "tools" / "Mail-agent"
sys.path.insert(0, str(MAIL_ROOT))


def test_fake_mail_draft_recent_and_reference_resolution(tmp_path) -> None:
    from mail_adapter.fake import FakeMailProvider
    from mail_tool.repository import MailRepository
    from mail_tool.service import MailService

    provider = FakeMailProvider()
    service = MailService(
        provider=provider,
        references=MailRepository(tmp_path / "mail.db"),
    )

    created = service.draft_create(
        owner_user_id="user-1",
        to=("alice@example.test",),
        subject="Release notes",
        body="secret body must not be persisted",
        operation_id="op-1",
    )
    assert created["status"] == "completed"
    assert created["reference_id"]
    assert "body" not in created

    recent = service.list_recent(owner_user_id="user-1")
    assert recent["status"] == "completed"
    assert recent["items"][0]["subject"] == "Release notes"
    assert "secret body" not in str(recent)

    resolved = service.resolve_reference(
        owner_user_id="user-1", expression="release notes"
    )
    assert resolved["status"] == "resolved"
    assert resolved["selected_reference_id"] == created["reference_id"]


def test_mail_database_rejects_injected_path_and_has_no_body_column(tmp_path) -> None:
    import sqlite3

    from mail_tool.repository import MailRepository

    try:
        MailRepository(str(tmp_path / "mail.db; DROP TABLE mail_references"))
    except ValueError:
        pass
    else:
        raise AssertionError("SQL/path injection must be rejected")
    database = tmp_path / "mail.db"
    repository = MailRepository(database)
    repository.close()
    columns = {
        row[1]
        for row in sqlite3.connect(database).execute("PRAGMA table_info(mail_references)")
    }
    assert "body" not in columns
    assert "body_text" not in columns


def test_mail_plugin_registers_resolve_and_draft_tools(monkeypatch, tmp_path) -> None:
    import importlib.util
    import json
    import types

    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **kwargs: json.dumps(data or kwargs)
    registry.tool_error = lambda message, **kwargs: json.dumps({"error": message, **kwargs})
    tools = types.ModuleType("tools")
    tools.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)
    monkeypatch.setenv("MAIL_PROVIDER", "fake")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.setenv(
        "MAIL_REFERENCE_DB", "${HERMES_HOME}/data/mail/references.db"
    )

    spec = importlib.util.spec_from_file_location(
        "secretary_mail_test_plugin",
        REPO_ROOT / "hermes-secretary-design/plugins/secretary_mail/__init__.py",
    )
    assert spec and spec.loader
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)

    class Context:
        def __init__(self):
            self.entries = {}

        def register_tool(self, **kwargs):
            self.entries[kwargs["name"]] = kwargs

    context = Context()
    plugin.set_caller_resolver(lambda _kwargs: "mail")
    plugin.register(context)
    assert {"mail_draft_create", "mail_list_recent", "mail_resolve_reference"} <= set(
        context.entries
    )

    result = json.loads(
        context.entries["mail_draft_create"]["handler"](
            {"to": ["alice@example.test"], "subject": "Subject", "body": "body"},
            session_id="session-1",
            task_id="task-1",
        )
    )
    assert result["status"] == "completed"
    assert (tmp_path / "hermes" / "data" / "mail" / "references.db").is_file()
    assert "body" not in result
