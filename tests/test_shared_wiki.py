from __future__ import annotations

import importlib.util
import json
import ssl
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from urllib.request import HTTPSHandler, ProxyHandler, build_opener

import pytest
import yaml

from runtime.config import RuntimeSettings, write_configs

ROOT = Path(__file__).resolve().parents[1]


def test_wiki_render(monkeypatch, tmp_path):
    for key, value in {
        "SHARED_WIKI_URL": "https://wiki.test",
        "SHARED_WIKI_TOKEN": "fixture",
        "SHARED_WIKI_OWNER_USER_ID": "100",
        "SHARED_WIKI_PRIVATE_CHANNEL_IDS": "201,202,203",
        "SECRETARY_INSTALL_SUPERMEMORY": "0",
    }.items():
        monkeypatch.setenv(key, value)
    settings = RuntimeSettings("2", "201", "203", worker_channel_id="202", free_response_channel_ids=("203",))
    write_configs(tmp_path, settings)
    discord = yaml.safe_load((tmp_path / "config.yaml").read_text())["discord"]
    assert discord["require_mention"] is True
    assert discord["auto_thread"] is True
    assert discord["free_response_channels"] == ["203"]
    assert discord["no_thread_channels"] == ["201", "202"]
    for profile in ("general", "worker", "calendar", "discussion_moa", "reviewer"):
        home = tmp_path / "profiles" / profile
        doc = yaml.safe_load((home / "config.yaml").read_text())
        enabled = profile in {"general", "worker"}
        assert (doc.get("memory", {}).get("provider") == "shared-wiki") == enabled
        assert (home / "skills/shared-wiki-memory/SKILL.md").exists() == enabled
        assert (home / ".env").exists() == enabled
        if enabled:
            assert doc["memory"]["user_profile_enabled"] is False
            assert "memory" in doc["toolsets"]
            assert doc["discord"]["no_thread_channels"] == [{"general": "201", "worker": "202"}[profile]]
    monkeypatch.setenv("SECRETARY_INSTALL_SUPERMEMORY", "1")
    with pytest.raises(ValueError, match="mutually exclusive"):
        write_configs(tmp_path, settings)
    monkeypatch.setenv("SECRETARY_INSTALL_SUPERMEMORY", "0")
    monkeypatch.delenv("SHARED_WIKI_URL")
    write_configs(tmp_path, settings)
    assert not (tmp_path / "profiles/general/shared-wiki.json").exists()
    assert "SHARED_WIKI_TOKEN" not in (tmp_path / "profiles/general/.env").read_text()


@pytest.fixture
def wiki(monkeypatch, tmp_path):
    seen = []
    responses = {
        "/v1/recall": {"status": "ok", "facts": [{"statement": "Prefers green tea"}]},
        "/v1/forget": {"status": "confirmation_required", "confirmation_token": "abc"},
        "/v1/forget/confirm": {"status": "accepted", "operation_id": "forget1"},
    }

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, body, self.headers.get("Authorization"), self.headers.get("Idempotency-Key")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(responses.get(self.path, {"status": "accepted"})).encode())

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for name, attrs in {
            "agent.memory_provider": {"MemoryProvider": object},
            "hermes_cli.config": {"get_env_value_prefer_dotenv": lambda _: "fixture"},
            "hermes_constants": {"get_hermes_home": lambda: tmp_path},
        }.items():
            stub = ModuleType(name)
            vars(stub).update(attrs)
            monkeypatch.setitem(sys.modules, name, stub)
        spec = importlib.util.spec_from_file_location("shared_wiki_test", ROOT / "plugins/shared-wiki/__init__.py")
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        (tmp_path / "shared-wiki.json").write_text(json.dumps({
            "url": f"https://localhost:{server.server_port}",
            "owner_user_id": "12", "owner_chat_ids": ["34"],
        }))
        provider = plugin.SharedWikiProvider()
        provider.client.opener = build_opener(
            ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=str(cert)))
        )
        provider.initialize("test", hermes_home=str(tmp_path), platform="discord",
                            chat_id="34", agent_context="primary")
        yield provider, seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_owner_turn_search_explicit_save_forget(wiki):
    provider, seen = wiki
    schemas = {item["name"] for item in provider.get_tool_schemas()}
    spec = yaml.safe_load((ROOT / "api/shared-wiki.openapi.yaml").read_text())
    assert schemas == {op["operationId"] for path in spec["paths"].values()
                       for key, op in path.items() if key in {"get", "post"}}
    raw = "Preamble! Can you remind me what beverages I normally prefer to order?"
    provider.on_turn_start(1, raw, author_id="99")
    assert not provider.prefetch(raw, session_id="test")
    assert seen == []
    provider.on_turn_start(2, raw, author_id="12")
    assert "Prefers green tea" in provider.prefetch(raw, session_id="test")
    assert seen[0][0] == "/v1/recall"
    assert seen[0][1]["query"] != raw
    provider.sync_turn(raw, "answer")
    assert len(seen) == 1
    provider.handle_tool_call("memory_remember", {"statement": "Prefers green tea"})
    assert seen[-1][1]["statement"] == "Prefers green tea"
    assert seen[-1][2] == "Bearer fixture"
    assert len(seen[-1][3]) == 64
    assert raw not in json.dumps(seen)
    provider.on_turn_start(3, "緑茶の好みを忘れて", author_id="12")
    provider.handle_tool_call("memory_forget", {"target_or_query": "緑茶"})
    args = {"confirmation_token": "abc"}
    assert json.loads(provider.handle_tool_call("memory_forget_confirm", args))["status"] == "denied"
    provider.on_turn_start(4, "記憶の内容を確認したい", author_id="12")
    assert json.loads(provider.handle_tool_call("memory_forget_confirm", args))["status"] == "denied"
    provider.on_turn_start(5, "忘却を確認", author_id="99")
    assert json.loads(provider.handle_tool_call("memory_forget_confirm", args))["status"] == "denied"
    provider.on_turn_start(6, "忘却を確認", author_id="12")
    assert json.loads(provider.handle_tool_call("memory_forget_confirm", args))["status"] == "accepted"


def test_prefetch_extracts_search_terms_from_short_japanese_question(wiki):
    provider, seen = wiki
    question = "好きな飲み物は何"
    provider.on_turn_start(1, question, author_id="12")
    assert "Prefers green tea" in provider.prefetch(question, session_id="test")
    assert seen[0][0] == "/v1/recall"
    query = seen[0][1]["query"]
    assert question not in query
    assert any("飲" in term for term in query.split())


def test_owner_can_confirm_forget_with_polite_japanese(wiki):
    provider, _ = wiki
    provider.on_turn_start(1, "緑茶の好みを忘れて", author_id="12")
    provider.handle_tool_call("memory_forget", {"target_or_query": "緑茶"})
    args = {"confirmation_token": "abc"}
    provider.on_turn_start(2, "「はい、忘れてください」と書いてある", author_id="12")
    assert json.loads(provider.handle_tool_call("memory_forget_confirm", args))["status"] == "denied"
    provider.on_turn_start(3, "はい、忘れてください。", author_id="12")
    assert json.loads(provider.handle_tool_call("memory_forget_confirm", args))["status"] == "accepted"


def test_prefetch_keeps_japanese_search_terms_after_a_preamble(wiki):
    provider, seen = wiki
    question = "ところでちょっと確認したいのですが好きな飲み物は何"
    provider.on_turn_start(1, question, author_id="12")
    assert "Prefers green tea" in provider.prefetch(question, session_id="test")
    assert "飲み" in seen[0][1]["query"].split()
