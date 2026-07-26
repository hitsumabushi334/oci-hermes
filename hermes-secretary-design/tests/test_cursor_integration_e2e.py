"""Local HTTP integration tests for the Hermes Cursor adapter stack."""

from __future__ import annotations

import importlib.util
import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).parents[1]
ADAPTER_PATH = ROOT / "cursor" / "adapter.py"
ADAPTER_KEY = "integration-adapter-key-0001"
BRAND_TEXT = "Claude Code、Anthropic、anthropic.com、claude.aiについて比較する。"


def _load_adapter_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hermes_cursor_adapter_e2e", ADAPTER_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _hermes_native_headers(key: str = ADAPTER_KEY) -> dict[str, str]:
    """Hermes Chat Completions transport headers (spec 3.1): Authorization + Content-Type only."""
    return {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }


def _classified_headers(
    key: str = ADAPTER_KEY,
    *,
    classification: str = "INTERNAL",
) -> dict[str, str]:
    """Auth + Content-Type + X-Hermes-Data-Classification for classified-path tests."""
    return {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "X-Hermes-Data-Classification": classification,
    }


def _http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    payload = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=payload, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers.items()), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read()


def _extract_turn_nonce(messages: list[dict[str, Any]]) -> str:
    suffix = messages[-1]["content"]
    return suffix.split("TURN_NONCE=", 1)[1].splitlines()[0]




def _post_chat_requests(proxy_state: FakeProxyState) -> list[dict[str, Any]]:
    return [
        item
        for item in proxy_state.requests
        if item["method"] == "POST" and item["path"].endswith("/chat/completions")
    ]

class FakeProxyState:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.models: list[dict[str, str]] = [{"id": "auto", "object": "model"}]
        self.upstream_done = threading.Event()
        self.stream_delay_seconds = 0.25
        self.lock = threading.Lock()

    def record(self, method: str, path: str, body: bytes) -> None:
        parsed: Any = None
        if body:
            parsed = json.loads(body.decode("utf-8"))
        with self.lock:
            self.requests.append({"method": method, "path": path, "body": parsed})


class FakeProxyHTTPServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], state: FakeProxyState) -> None:
        self.state = state
        super().__init__(address, FakeProxyHandler)


class FakeProxyHandler(BaseHTTPRequestHandler):
    server: FakeProxyHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        self.server.state.record("GET", self.path, b"")
        if self.path.endswith("/models"):
            payload = json.dumps({"object": "list", "data": self.server.state.models}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        self.server.state.record("POST", self.path, raw)
        if not self.path.endswith("/chat/completions"):
            self.send_response(404)
            self.end_headers()
            return
        request = json.loads(raw.decode("utf-8"))
        if request.get("stream"):
            self._stream_chat()
            return
        self._sync_chat(request)

    def _sync_chat(self, request: dict[str, Any]) -> None:
        messages = request.get("messages", [])
        user_text = ""
        for message in messages:
            if message.get("role") == "user" and isinstance(message.get("content"), str):
                user_text = message["content"]
        if any(message.get("role") == "tool" for message in messages):
            content = "Tool result received."
        elif BRAND_TEXT in user_text:
            content = BRAND_TEXT
        elif "TOOL_ROUND" in user_text:
            nonce = _extract_turn_nonce(messages)
            content = (
                f"<<<HERMES_TOOL_CALL:{nonce}>>>\n"
                '{"name":"calendar_search","arguments":{"date":"2026-07-26"}}\n'
                f"<<<END_HERMES_TOOL_CALL:{nonce}>>>"
            )
        elif user_text == "TOOL_NAMED":
            nonce = _extract_turn_nonce(messages)
            content = (
                f"<<<HERMES_TOOL_CALL:{nonce}>>>\n"
                '{"name":"calendar_search","arguments":{"date":"2026-07-26"}}\n'
                f"<<<END_HERMES_TOOL_CALL:{nonce}>>>"
            )
        elif "TOOL_NONE" in user_text:
            nonce = _extract_turn_nonce(messages)
            content = (
                f"<<<HERMES_TOOL_CALL:{nonce}>>>\n"
                '{"name":"calendar_search","arguments":{"date":"2026-07-26"}}\n'
                f"<<<END_HERMES_TOOL_CALL:{nonce}>>>"
            )
        elif "TOOL_REQUIRED_TEXT" in user_text:
            content = "No tool for you."
        elif "TOOL_NAMED_OTHER" in user_text:
            nonce = _extract_turn_nonce(messages)
            content = (
                f"<<<HERMES_TOOL_CALL:{nonce}>>>\n"
                '{"name":"other_tool","arguments":{"date":"2026-07-26"}}\n'
                f"<<<END_HERMES_TOOL_CALL:{nonce}>>>"
            )
        else:
            content = f"echo:{user_text}"
        body = {
            "object": "chat.completion",
            "model": request.get("model", "auto"),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8},
        }
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _write_chunked(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):x}\r\n".encode("ascii"))
        self.wfile.write(data)
        self.wfile.write(b"\r\n")
        self.wfile.flush()

    def _stream_chat(self) -> None:
        chunk = {
            "id": "chatcmpl-stream",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {"content": "partial"}, "finish_reason": None}],
        }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        first = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")
        self._write_chunked(first)
        time.sleep(self.server.state.stream_delay_seconds)
        self._write_chunked(b"data: [DONE]\n\n")
        self._write_chunked(b"")
        self.server.state.upstream_done.set()


class AdapterStack:
    def __init__(self, adapter_module: ModuleType, proxy_state: FakeProxyState) -> None:
        self.adapter_module = adapter_module
        self.proxy_state = proxy_state
        self.proxy_port = _free_port()
        self.adapter_port = _free_port()
        self.proxy_server = FakeProxyHTTPServer(("127.0.0.1", self.proxy_port), proxy_state)
        config = adapter_module.AdapterConfig(
            adapter_key=ADAPTER_KEY,
            proxy_base_url=f"http://127.0.0.1:{self.proxy_port}/v1",
            host="127.0.0.1",
            port=self.adapter_port,
        )
        self.adapter_server = adapter_module.CursorAdapterHTTPServer(
            ("127.0.0.1", self.adapter_port),
            adapter_module.CursorAdapter(config),
        )
        self._proxy_thread = threading.Thread(target=self.proxy_server.serve_forever, daemon=True)
        self._adapter_thread = threading.Thread(target=self.adapter_server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.adapter_port}/v1"

    def start(self) -> None:
        self._proxy_thread.start()
        self._adapter_thread.start()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            try:
                status, _, _ = _http_json("GET", f"http://127.0.0.1:{self.adapter_port}/health", timeout=0.5)
                if status == 200:
                    return
            except (urllib.error.URLError, TimeoutError):
                time.sleep(0.02)
        raise RuntimeError("adapter did not become ready")

    def close(self) -> None:
        self.adapter_server.shutdown()
        self.adapter_server.server_close()
        self.proxy_server.shutdown()
        self.proxy_server.server_close()


@pytest.fixture
def adapter_module() -> ModuleType:
    return _load_adapter_module()


@pytest.fixture
def stack(adapter_module: ModuleType) -> AdapterStack:
    proxy_state = FakeProxyState()
    runtime = AdapterStack(adapter_module, proxy_state)
    runtime.start()
    try:
        yield runtime
    finally:
        runtime.close()


def _calendar_tool() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "calendar_search",
            "description": "Search calendar",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "required": ["date"],
                "properties": {"date": {"type": "string"}},
            },
        },
    }


def test_classified_internal_headers_text_success_hits_proxy_once(stack: AdapterStack) -> None:
    status, _, body = _http_json(
        "POST",
        f"{stack.base_url}/chat/completions",
        headers=_classified_headers(),
        body={
            "model": "cursor-auto@1",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    payload = json.loads(body.decode("utf-8"))
    assert status == 200
    assert payload["choices"][0]["message"]["content"] == "echo:hello"
    assert len(_post_chat_requests(stack.proxy_state)) == 1
    assert _post_chat_requests(stack.proxy_state)[0]["method"] == "POST"


def test_model_catalog_auth_path(stack: AdapterStack) -> None:
    status, _, body = _http_json("GET", f"{stack.base_url}/models", headers=_hermes_native_headers())
    payload = json.loads(body.decode("utf-8"))
    assert status == 200
    model_ids = {item["id"] for item in payload["data"]}
    assert model_ids == {"cursor-auto@1", "cursor-confidential@1"}
    assert any(item["owned_by"] == "cursor-adapter" for item in payload["data"])
    assert stack.proxy_state.requests and stack.proxy_state.requests[0]["method"] == "GET"


def test_tool_round_trip_auto(stack: AdapterStack) -> None:
    first_status, _, first_body = _http_json(
        "POST",
        f"{stack.base_url}/chat/completions",
        headers=_classified_headers(),
        body={
            "model": "cursor-auto@1",
            "messages": [{"role": "user", "content": "TOOL_ROUND please"}],
            "tools": [_calendar_tool()],
            "tool_choice": "auto",
        },
    )
    first_payload = json.loads(first_body.decode("utf-8"))
    assert first_status == 200
    tool_call = first_payload["choices"][0]["message"]["tool_calls"][0]
    second_status, _, second_body = _http_json(
        "POST",
        f"{stack.base_url}/chat/completions",
        headers=_classified_headers(),
        body={
            "model": "cursor-auto@1",
            "messages": [
                {"role": "user", "content": "TOOL_ROUND please"},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [tool_call],
                },
                {
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "content": json.dumps({"ok": True}, ensure_ascii=False),
                },
            ],
            "tools": [_calendar_tool()],
        },
    )
    second_payload = json.loads(second_body.decode("utf-8"))
    assert second_status == 200
    assert second_payload["choices"][0]["message"]["content"] == "Tool result received."
    assert len(_post_chat_requests(stack.proxy_state)) == 2


@pytest.mark.parametrize(
    ("marker", "tool_choice", "expect_tool_call", "expect_error"),
    [
        ("TOOL_NONE", "none", False, True),
        ("TOOL_REQUIRED_TEXT", "required", False, True),
        ("TOOL_NAMED", {"type": "function", "function": {"name": "calendar_search"}}, True, False),
        ("TOOL_NAMED_OTHER", {"type": "function", "function": {"name": "calendar_search"}}, False, True),
    ],
)
def test_tool_choice_modes_over_http(
    stack: AdapterStack,
    marker: str,
    tool_choice: Any,
    expect_tool_call: bool,
    expect_error: bool,
) -> None:
    status, _, body = _http_json(
        "POST",
        f"{stack.base_url}/chat/completions",
        headers=_classified_headers(),
        body={
            "model": "cursor-auto@1",
            "messages": [{"role": "user", "content": marker}],
            "tools": [_calendar_tool()],
            "tool_choice": tool_choice,
        },
    )
    payload = json.loads(body.decode("utf-8"))
    if expect_error:
        assert status == 422
        assert payload["error"]["code"] == "TOOL_PROTOCOL_VIOLATION"
        return
    assert status == 200
    message = payload["choices"][0]["message"]
    if expect_tool_call:
        assert message["tool_calls"]
    else:
        assert message.get("content")


def test_toolless_stream_first_chunk_before_upstream_completes(
    adapter_module: ModuleType,
) -> None:
    proxy_state = FakeProxyState()
    proxy_state.stream_delay_seconds = 0.35
    runtime = AdapterStack(adapter_module, proxy_state)
    runtime.start()
    try:
        request = urllib.request.Request(
            f"{runtime.base_url}/chat/completions",
            data=json.dumps(
                {
                    "model": "cursor-auto@1",
                    "messages": [{"role": "user", "content": "stream"}],
                    "stream": True,
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            headers=_classified_headers(),
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5.0) as response:
            first_line = response.readline()
            assert first_line.startswith(b"data:")
            assert not proxy_state.upstream_done.is_set()
            remainder = response.read()
        assert proxy_state.upstream_done.is_set()
        assert b"[DONE]" in remainder
    finally:
        runtime.close()


def test_japanese_brand_body_is_byte_preserved(stack: AdapterStack) -> None:
    status, _, body = _http_json(
        "POST",
        f"{stack.base_url}/chat/completions",
        headers=_classified_headers(),
        body={
            "model": "cursor-auto@1",
            "messages": [{"role": "user", "content": BRAND_TEXT}],
        },
    )
    payload = json.loads(body.decode("utf-8"))
    assert status == 200
    assert payload["choices"][0]["message"]["content"] == BRAND_TEXT


def test_bad_adapter_key_is_rejected(stack: AdapterStack) -> None:
    status, _, body = _http_json(
        "POST",
        f"{stack.base_url}/chat/completions",
        headers=_classified_headers("wrong-key"),
        body={"model": "cursor-auto@1", "messages": [{"role": "user", "content": "x"}]},
    )
    payload = json.loads(body.decode("utf-8"))
    assert status == 401
    assert payload["error"]["code"] == "AUTH_FAILED"
    assert _post_chat_requests(stack.proxy_state) == []


def test_unhealthy_catalog_returns_upstream_unavailable(adapter_module: ModuleType) -> None:
    proxy_state = FakeProxyState()
    proxy_state.models = []
    runtime = AdapterStack(adapter_module, proxy_state)
    runtime.start()
    try:
        status, _, body = _http_json("GET", f"{runtime.base_url}/models", headers=_hermes_native_headers())
        payload = json.loads(body.decode("utf-8"))
        assert status == 502
        assert payload["error"]["code"] == "UPSTREAM_UNAVAILABLE"
    finally:
        runtime.close()


def test_proxy_down_returns_upstream_unavailable(adapter_module: ModuleType) -> None:
    dead_port = _free_port()
    config = adapter_module.AdapterConfig(
        adapter_key=ADAPTER_KEY,
        proxy_base_url=f"http://127.0.0.1:{dead_port}/v1",
        host="127.0.0.1",
        port=_free_port(),
    )
    server = adapter_module.CursorAdapterHTTPServer(
        ("127.0.0.1", config.port),
        adapter_module.CursorAdapter(config),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            try:
                status, _, _ = _http_json(
                    "GET",
                    f"http://127.0.0.1:{config.port}/health",
                    timeout=0.5,
                )
                if status == 200:
                    break
            except (urllib.error.URLError, TimeoutError):
                time.sleep(0.02)
        status, _, body = _http_json(
            "POST",
            f"http://127.0.0.1:{config.port}/v1/chat/completions",
            headers=_classified_headers(),
            body={"model": "cursor-auto@1", "messages": [{"role": "user", "content": "x"}]},
        )
        payload = json.loads(body.decode("utf-8"))
        assert status == 504
        assert payload["error"]["code"] in {"UPSTREAM_TIMEOUT", "UPSTREAM_UNAVAILABLE"}
    finally:
        server.shutdown()
        server.server_close()


def test_adapter_down_connection_refused() -> None:
    port = _free_port()
    with pytest.raises((urllib.error.URLError, ConnectionRefusedError)):
        _http_json(
            "GET",
            f"http://127.0.0.1:{port}/health",
            timeout=0.5,
        )


def test_empty_adapter_key_file_rejected(adapter_module: ModuleType, tmp_path: Path) -> None:
    key_file = tmp_path / "empty.key"
    key_file.write_text("\n", encoding="utf-8")
    with pytest.raises(ValueError, match="HERMES_CURSOR_ADAPTER_KEY_FILE"):
        adapter_module.AdapterConfig.from_env(
            {
                "HERMES_CURSOR_ADAPTER_KEY_FILE": str(key_file),
            }
        )


def test_health_strictness_reports_degraded_without_models(adapter_module: ModuleType) -> None:
    proxy_state = FakeProxyState()
    proxy_state.models = []
    runtime = AdapterStack(adapter_module, proxy_state)
    runtime.start()
    try:
        status, _, body = _http_json("GET", f"http://127.0.0.1:{runtime.adapter_port}/health")
        payload = json.loads(body.decode("utf-8"))
        assert status == 200
        assert payload["status"] == "degraded"
        assert payload["upstream"] == "unavailable"
    finally:
        runtime.close()


def test_hermes_native_headers_deny_cursor_auto_without_classification(stack: AdapterStack) -> None:
    """Break: native Hermes headers (no classification) allow cursor-auto@1 over HTTP."""
    status, _, body = _http_json(
        "POST",
        f"{stack.base_url}/chat/completions",
        headers=_hermes_native_headers(),
        body={
            "model": "cursor-auto@1",
            "messages": [{"role": "user", "content": "should-deny"}],
        },
    )
    payload = json.loads(body.decode("utf-8"))
    assert status == 403
    assert payload["error"]["code"] == "CLASSIFICATION_DENIED"
    assert _post_chat_requests(stack.proxy_state) == []


def test_hermes_native_headers_no_idempotency_or_classification_succeeds_with_confidential_alias(stack: AdapterStack) -> None:
    """Break: conflating classified INTERNAL path with true Hermes Chat Completions headers."""
    status, _, body = _http_json(
        "POST",
        f"{stack.base_url}/chat/completions",
        headers=_hermes_native_headers(),
        body={
            "model": "cursor-confidential@1",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    payload = json.loads(body.decode("utf-8"))
    assert status == 200
    assert payload["choices"][0]["message"]["content"] == "echo:hello"
    assert len(_post_chat_requests(stack.proxy_state)) == 1


def test_classified_internal_headers_allow_cursor_auto(stack: AdapterStack) -> None:
    """Classified INTERNAL path allows cursor-auto@1 (not Hermes-native transport)."""
    status, _, body = _http_json(
        "POST",
        f"{stack.base_url}/chat/completions",
        headers=_classified_headers(),
        body={
            "model": "cursor-auto@1",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    payload = json.loads(body.decode("utf-8"))
    assert status == 200
    assert payload["choices"][0]["message"]["content"] == "echo:hello"
    assert len(_post_chat_requests(stack.proxy_state)) == 1


def test_http_classification_restricted_never_hits_proxy(stack: AdapterStack) -> None:
    """Break: RESTRICTED still reaches Fake Proxy over real HTTP adapter."""
    for model in ("cursor-auto@1", "cursor-confidential@1"):
        status, _, body = _http_json(
            "POST",
            f"{stack.base_url}/chat/completions",
            headers=_classified_headers(classification="RESTRICTED"),
            body={
                "model": model,
                "messages": [{"role": "user", "content": "restricted"}],
            },
        )
        payload = json.loads(body.decode("utf-8"))
        assert status == 403
        assert payload["error"]["code"] == "CLASSIFICATION_DENIED"
    assert _post_chat_requests(stack.proxy_state) == []


def test_http_classification_confidential_denies_cursor_auto(stack: AdapterStack) -> None:
    """Break: explicit CONFIDENTIAL + cursor-auto@1 is accepted over HTTP."""
    status, _, body = _http_json(
        "POST",
        f"{stack.base_url}/chat/completions",
        headers=_classified_headers(classification="CONFIDENTIAL"),
        body={
            "model": "cursor-auto@1",
            "messages": [{"role": "user", "content": "nope"}],
        },
    )
    payload = json.loads(body.decode("utf-8"))
    assert status == 403
    assert payload["error"]["code"] == "CLASSIFICATION_DENIED"
    assert _post_chat_requests(stack.proxy_state) == []
