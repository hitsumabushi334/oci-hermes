from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def _load(monkeypatch, root: Path):
    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **extra: json.dumps(data if data is not None else extra)
    registry.tool_error = lambda message, **extra: json.dumps({"error": str(message), **extra})
    tools = types.ModuleType("tools")
    tools.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)
    monkeypatch.setenv("ARTIFACT_ROOT", str(root))
    spec = importlib.util.spec_from_file_location(
        "secretary_artifacts_test_plugin", ROOT / "plugins" / "secretary_artifacts" / "__init__.py"
    )
    assert spec and spec.loader
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    return plugin


class Context:
    def __init__(self) -> None:
        self.entries = {}

    def register_tool(self, **kwargs) -> None:
        self.entries[kwargs["name"]] = kwargs


def test_artifact_register_and_resolve_stay_under_root(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)
    source = tmp_path / "reports" / "daily.txt"
    source.parent.mkdir()
    source.write_text("report", encoding="utf-8")
    context = Context()
    plugin.register(context)
    registered = json.loads(context.entries["artifact_register"]["handler"]({"path": "reports/daily.txt"}))
    assert registered["success"] is True
    resolved = json.loads(context.entries["artifact_resolve"]["handler"]({"artifact_id": registered["artifact_id"]}))
    assert resolved["artifact_id"] == registered["artifact_id"]
    escaped = json.loads(context.entries["artifact_register"]["handler"]({"path": "../secret.txt"}))
    assert escaped["status"] == "denied"


def test_artifact_resolve_rejects_absolute_path(monkeypatch, tmp_path: Path) -> None:
    plugin = _load(monkeypatch, tmp_path)
    context = Context()
    plugin.register(context)
    result = json.loads(context.entries["artifact_resolve"]["handler"]({"path": str(tmp_path / "x")}))
    assert result["status"] == "denied"


def test_artifact_registry_survives_plugin_reload(monkeypatch, tmp_path: Path) -> None:
    """Registry is persisted to SQLite, not an in-memory dict."""
    source = tmp_path / "reports" / "daily.txt"
    source.parent.mkdir()
    source.write_text("report", encoding="utf-8")

    first = _load(monkeypatch, tmp_path)
    context = Context()
    first.register(context)
    registered = json.loads(context.entries["artifact_register"]["handler"]({"path": "reports/daily.txt"}))
    assert registered["success"] is True
    artifact_id = registered["artifact_id"]

    # Simulate a fresh process by reloading the plugin module without touching the registry.
    second = _load(monkeypatch, tmp_path)
    context2 = Context()
    second.register(context2)
    resolved = json.loads(context2.entries["artifact_resolve"]["handler"]({"artifact_id": artifact_id}))
    assert resolved["success"] is True
    assert resolved["artifact_id"] == artifact_id


@pytest.fixture
def artifact_tools(monkeypatch, tmp_path):
    plugin = _load(monkeypatch, tmp_path)
    constants = types.ModuleType("hermes_constants")
    monkeypatch.setattr(constants, "get_hermes_home_override", lambda: "/runtime/profiles/general", raising=False)
    monkeypatch.setattr(constants, "profile_name_for_home", lambda path: path.rsplit("/", 1)[-1], raising=False)
    monkeypatch.setitem(sys.modules, "hermes_constants", constants)
    gateway = types.ModuleType("gateway")
    gateway.__path__ = []
    session = types.ModuleType("gateway.session_context")
    monkeypatch.setattr(
        session, "bound_session_env", lambda name: "user-1" if name == "HERMES_SESSION_ACTOR_ID" else "",
        raising=False,
    )
    monkeypatch.setitem(sys.modules, "gateway", gateway)
    monkeypatch.setitem(sys.modules, "gateway.session_context", session)
    ctx = Context()
    plugin.register(ctx)

    def call(name, args, **kwargs):
        return json.loads(ctx.entries[name]["handler"](args, **{"session_id": "sess-1", **kwargs}))

    return plugin, ctx, call


def test_general_text_registers_owned_integrity_and_does_not_overwrite(artifact_tools, tmp_path):
    _, ctx, call = artifact_tools
    for name, properties in (
        ("create_text_artifact", {"filename", "content"}),
        ("run_general_python_sandbox", {"code", "timeout_seconds"}),
    ):
        tool = ctx.entries[name]
        assert tool["toolset"] == "secretary_general_artifacts"
        assert set(tool["schema"]["parameters"]["properties"]) == properties
        assert tool["schema"]["parameters"]["additionalProperties"] is False

    args = {"filename": "調査結果.md", "content": "# 調査結果\n"}
    first = call("create_text_artifact", args)
    second = call("create_text_artifact", {**args, "content": ""})
    assert first["success"] and second["success"]
    assert first["artifact_id"] != second["artifact_id"]
    assert second["size_bytes"] == 0
    payload = args["content"].encode()
    digest = hashlib.sha256(payload).hexdigest()
    relative = f"general/{first['artifact_id']}/{args['filename']}"
    assert (tmp_path / relative).read_bytes() == payload
    assert first["content_hash"] == f"sha256:{digest}"
    assert first["storage_uri"] == f"artifact-store://{first['artifact_id']}"
    with sqlite3.connect(tmp_path / "registry.db") as conn:
        assert conn.execute(
            """SELECT relative_path, mime_type, owner_profile, owner_user_id,
                      owner_session_id, content_sha256, size_bytes, filename
               FROM artifact_registry WHERE artifact_id = ?""",
            (first["artifact_id"],),
        ).fetchone() == (relative, "text/markdown", "general", "user-1", "sess-1", digest, len(payload), args["filename"])


@pytest.mark.parametrize("name,args", [
    ("create_text_artifact", {"filename": "report.txt", "content": "ok"}),
    ("run_general_python_sandbox", {"code": "pass"}),
])
def test_general_tools_reject_spoofed_or_absent_context(artifact_tools, monkeypatch, tmp_path, name, args):
    _, _, call = artifact_tools
    monkeypatch.setenv("HERMES_PROFILE", "general")
    monkeypatch.setenv("HERMES_SESSION_ACTOR_ID", "spoofed")
    assert not call(name, args, session_id=None, caller_profile="general")["success"]
    assert not call(name, args, classification="RESTRICTED")["success"]
    monkeypatch.setattr(sys.modules["hermes_constants"], "profile_name_for_home", lambda _: "analysis")
    assert not call(name, args, caller_profile="general", profile_id="general")["success"]
    monkeypatch.setattr(sys.modules["hermes_constants"], "profile_name_for_home", lambda _: "general")
    monkeypatch.setattr(sys.modules["gateway.session_context"], "bound_session_env", lambda _: "")
    assert not call(name, args, owner_user_id="spoofed")["success"]
    assert not (tmp_path / "general").exists()


@pytest.mark.parametrize("filename", [
    "../report.md", "/name.md", r"C:\name.md", r"\\server\name.md", "a/b.md",
    "a..b.md", "name\x00.md", "name\x1f.md", ".hidden.md", "CON.md", "AUX.txt",
    "COM9.csv", "LPT1.json", "id_rsa.txt", "host.pem.md", "host.key.txt", "page.html",
])
def test_general_rejects_invalid_filenames(artifact_tools, filename):
    _, _, call = artifact_tools
    assert not call("create_text_artifact", {"filename": filename, "content": "safe"})["success"]


@pytest.mark.parametrize("filename,content", [
    ("a.json", "{not json}"), ("a.json", '{"n": NaN}'), ("a.csv", '"unterminated'),
    ("a.txt", "has\x00nul"), ("a.txt", "has\ud800surrogate"),
    ("a.txt", "classification: RESTRICTED"),
    ("a.txt", "-----BEGIN PRIVATE KEY-----"),
    ("a.txt", "sk-" + "a" * 24), ("a.txt", "ghp_" + "a" * 36),
    ("a.txt", "AIza" + "a" * 35),
    ("a.txt", "AWS_SECRET_ACCESS_KEY=short"), ("a.txt", "DISCORD_BOT_TOKEN=bad"),
    ("a.json", r'{"label":"RESTRIC\u0054ED"}'),
])
def test_general_rejects_invalid_or_sensitive_content(artifact_tools, filename, content):
    _, _, call = artifact_tools
    assert not call("create_text_artifact", {"filename": filename, "content": content})["success"]


def test_general_csv_sanitization_and_limits(artifact_tools, monkeypatch, tmp_path):
    _, _, call = artifact_tools
    result = call("create_text_artifact", {
        "filename": "table.csv", "content": '=SUM(A1),+cmd,-cmd,@cmd,\tcmd,"\rcmd",-12.34,正常',
    })
    assert result["success"]
    path = tmp_path / "general" / result["artifact_id"] / "table.csv"
    assert path.read_bytes().decode() == """'=SUM(A1),'+cmd,'-cmd,'@cmd,'\tcmd,"'\rcmd",-12.34,正常\r\n"""
    monkeypatch.setenv("GENERAL_MAX_TEXT_INPUT_BYTES", "2")
    assert not call("create_text_artifact", {"filename": "a.txt", "content": "字"})["success"]
    assert not call("create_text_artifact", {"filename": "a.txt", "content": "", "path": "x"})["success"]


def test_general_csv_bom_before_quoted_field(artifact_tools, tmp_path):
    _, _, call = artifact_tools
    result = call("create_text_artifact", {"filename": "table.csv", "content": '\ufeff"a,b",c'})
    assert result["success"]
    assert (tmp_path / "general" / result["artifact_id"] / "table.csv").read_bytes() == b'"a,b",c\r\n'


@pytest.mark.parametrize("override", [None, "/runtime"])
def test_authenticated_root_general_turn_uses_bound_gateway_identity(artifact_tools, monkeypatch, tmp_path, override):
    _, _, call = artifact_tools
    constants = sys.modules["hermes_constants"]
    monkeypatch.setattr(constants, "get_hermes_home_override", lambda: override)
    monkeypatch.setattr(constants, "get_hermes_home", lambda: "/runtime", raising=False)
    monkeypatch.setattr(constants, "profile_name_for_home", lambda _: "default")
    bound = {
        "HERMES_SESSION_ACTOR_ID": "root-user",
        "HERMES_SESSION_ID": "sess-1",
        "HERMES_SESSION_PLATFORM": "discord",
    }
    monkeypatch.setattr(sys.modules["gateway.session_context"], "bound_session_env", lambda name: bound.get(name, ""))
    args = {"filename": "report.txt", "content": "ok"}
    assert not call("create_text_artifact", args, session_id="different")["success"]
    bound["HERMES_SESSION_PROFILE"] = "analysis"
    assert not call("create_text_artifact", args)["success"]
    bound["HERMES_SESSION_PROFILE"] = ""
    assert call("create_text_artifact", args)["success"]
    with sqlite3.connect(tmp_path / "registry.db") as conn:
        assert conn.execute("SELECT owner_profile, owner_user_id FROM artifact_registry").fetchone() == (
            "general", "root-user",
        )
    del bound["HERMES_SESSION_ACTOR_ID"]
    monkeypatch.setenv("HERMES_SESSION_ACTOR_ID", "spoofed")
    assert not call("create_text_artifact", args)["success"]


def test_general_handoff_artifact_is_owned_by_the_original_requester(artifact_tools, monkeypatch, tmp_path):
    _, _, call = artifact_tools
    from runtime import escalation
    from runtime.discord_media import prepare_discord_outbound

    monkeypatch.setattr(escalation, "_lease_directory", lambda home=None: tmp_path / "router-turns")
    monkeypatch.setattr(sys.modules["gateway.session_context"], "bound_session_env", lambda _: "")
    args = {"filename": "report.txt", "content": "handoff report"}
    assert not call("create_text_artifact", args)["success"]
    with escalation.routed_turn(target="general", user_id="discord-requester") as marker:
        escalation.bind_routed_turn(session_id="sess-1", task_id="general-task", user_message=marker, platform="cli")
        artifact = call("create_text_artifact", args, task_id="general-task")
        assert artifact["success"]
        assert not call("create_text_artifact", args, session_id="another", task_id="other-task")["success"]
        escalation.clear_routed_turn(task_id="general-task")
    assert not call("create_text_artifact", args, task_id="general-task")["success"]
    directive = f'ARTIFACT_MEDIA:{artifact["artifact_id"]}'
    assert prepare_discord_outbound(
        directive, caller_profile="general", caller_user_id="discord-requester", caller_session_id="sess-1",
    ).attachments
    assert not prepare_discord_outbound(
        directive, caller_profile="general", caller_user_id="another", caller_session_id="sess-1",
    ).attachments


def test_general_csv_uses_credential_headers_to_validate_values(artifact_tools):
    _, _, call = artifact_tools
    args = {"filename": "table.csv"}
    assert call("create_text_artifact", {**args, "content": "name,AWS_SECRET_ACCESS_KEY\nexample, "})["success"]
    assert not call("create_text_artifact", {
        **args, "content": "\nname,AWS_SECRET_ACCESS_KEY\nexample," + "a" * 40,
    })["success"]


def test_general_csv_allows_token_usage_but_rejects_api_credentials(artifact_tools):
    _, _, call = artifact_tools

    def create(content):
        return call("create_text_artifact", {"filename": "tokens.csv", "content": content})["success"]

    assert create("input_tokens,output_tokens\n1200,340\n")
    assert create("cached_tokens,reasoning_tokens\n1200,340\n")
    assert create("total_tokens,prompt_tokens,completion_tokens\n1234,0,42.5\n")
    assert create("token_count\n123456\n0\n42.5\n")
    assert create("password\n[REDACTED]\n")
    assert not create("password\n1234\n")
    assert not create("api_key\nx\n")
    assert not create("api_token\nsupersecretvalue123456\n")


def test_legacy_migration_and_general_namespace_isolation(artifact_tools, tmp_path, monkeypatch):
    plugin, _, call = artifact_tools
    with sqlite3.connect(tmp_path / "registry.db") as conn:
        conn.execute("""CREATE TABLE artifact_registry (
            artifact_id TEXT PRIMARY KEY, relative_path TEXT NOT NULL, mime_type TEXT,
            registered_at TEXT NOT NULL DEFAULT (datetime('now')))""")
        conn.execute("INSERT INTO artifact_registry VALUES ('legacy', 'old.txt', NULL, datetime('now'))")
    (tmp_path / "old.txt").write_text("legacy text")
    plugin._init_registry()
    plugin._init_registry()
    general = call("create_text_artifact", {"filename": "a.txt", "content": "mine"})
    monkeypatch.setattr(sys.modules["hermes_constants"], "profile_name_for_home", lambda _: "analysis")
    assert call("artifact_resolve", {"artifact_id": "legacy"})["success"]
    assert not call("artifact_resolve", {"artifact_id": general["artifact_id"]})["success"]
    assert not call("artifact_register", {"path": "old.txt", "artifact_id": general["artifact_id"]})["success"]
    relative = f"general/{general['artifact_id']}/a.txt"
    assert not call("artifact_register", {"path": relative})["success"]
    assert call("artifact_register", {"path": "old.txt", "artifact_id": "legacy"})["success"]
    assert call("artifact_resolve", {"artifact_id": "legacy"}, session_id="other")["success"]
    with sqlite3.connect(tmp_path / "registry.db") as conn:
        assert conn.execute(
            "SELECT owner_profile, owner_user_id, owner_session_id, filename FROM artifact_registry WHERE artifact_id='legacy'"
        ).fetchone() == ("analysis", "user-1", "sess-1", "old.txt")


def test_general_does_not_follow_symlink_in_storage(artifact_tools, tmp_path, monkeypatch):
    _, _, call = artifact_tools
    target = tmp_path / "target"
    target.mkdir()
    (tmp_path / "general").symlink_to(target, target_is_directory=True)
    args = {"filename": "a.txt", "content": "ok"}
    assert not call("create_text_artifact", args)["success"]
    assert not list(target.iterdir())
    alias = tmp_path / "root-link"
    alias.symlink_to(target, target_is_directory=True)
    monkeypatch.setenv("ARTIFACT_ROOT", str(alias))
    assert not call("create_text_artifact", args)["success"]
    assert not list(target.iterdir())
