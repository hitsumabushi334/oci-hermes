from __future__ import annotations

import importlib.util
import json
import sys
import threading
import time
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parents[1]
ADAPTER_PATH = ROOT / "cursor" / "adapter.py"
FIXTURES_PATH = ROOT / "cursor" / "protocol-fixtures.json"
TIMEOUT_CONTRACT_PATH = ROOT / "cursor" / "timeout_contract.py"
HANDLER_PATH = ROOT / "cursor" / "hooks" / "cursor-proxy-supervisor" / "handler.py"


def _load_module(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def adapter_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hermes_cursor_adapter_test", ADAPTER_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["hermes_cursor_adapter_test"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def timeout_contract_module() -> ModuleType:
    return _load_module(
        TIMEOUT_CONTRACT_PATH,
        f"cursor_timeout_contract_adapter_{id(object())}",
    )


@pytest.fixture
def handler_module() -> ModuleType:
    return _load_module(
        HANDLER_PATH,
        f"cursor_proxy_handler_adapter_{id(object())}",
    )


class FakeUpstream:
    def __init__(self, response: dict | callable) -> None:
        self.response = response
        self.calls: list[dict] = []

    def __call__(self, request: dict) -> dict:
        self.calls.append(request)
        return self.response(request) if callable(self.response) else self.response


def _adapter(module: ModuleType, upstream: FakeUpstream):
    config = module.AdapterConfig(
        adapter_key="adapter-secret",
        proxy_base_url="http://127.0.0.1:8765/v1",
        max_concurrency=2,
        idempotency_ttl_seconds=600,
        idempotency_max_entries=128,
        max_turn_seconds=900,
    )
    return module.CursorAdapter(config, upstream_call=upstream)


def _native_headers(key: str = "adapter-secret") -> dict[str, str]:
    """Hermes Chat Completions transport headers (spec 3.1): Authorization + Content-Type only."""
    return {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }


def _headers(
    key: str = "adapter-secret",
    *,
    idem: str | None = "idem-0001",
    classification: str | None = "INTERNAL",
    model_alias: str | None = None,
) -> dict[str, str]:
    """Classified-path simulation headers. Idempotency-Key is optional and never auto-injected.

    Default classification=INTERNAL is classified simulation (not Hermes-native transport).
    Use _native_headers() when the test must omit X-Hermes-Data-Classification.
    """
    headers = _native_headers(key)
    if idem is not None:
        headers["Idempotency-Key"] = idem
    if classification is not None:
        headers["X-Hermes-Data-Classification"] = classification
    if model_alias is not None:
        headers["X-Hermes-Model-Alias"] = model_alias
    return headers


def _stream_response(module: ModuleType, chunks: list[bytes], close_event: threading.Event | None = None):
    def iterator():
        for chunk in chunks:
            yield chunk

    close = close_event.set if close_event is not None else None
    return {"_stream": module.UpstreamStream(iterator=iterator(), close=close)}


def _consume_stream(response) -> bytes:
    assert response.stream is not None
    return b"".join(response.stream.iterator)


def _recording_handler(module: ModuleType):
    headers_sent: list[tuple[str, str]] = []
    written: list[bytes] = []
    flush_count = 0

    class RecordingWFile:
        def write(self, data: bytes) -> None:
            written.append(data)

        def flush(self) -> None:
            nonlocal flush_count
            flush_count += 1

    handler = module.AdapterRequestHandler.__new__(module.AdapterRequestHandler)
    handler.wfile = RecordingWFile()
    handler.send_response = lambda code: None
    handler.send_header = lambda key, value: headers_sent.append((key, value))
    handler.end_headers = lambda: None
    return handler, headers_sent, written, lambda: flush_count


def test_protocol_fixtures_are_accepted_or_rejected_as_specified(adapter_module: ModuleType) -> None:
    fixtures = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))

    for fixture in fixtures:
        result = adapter_module.parse_upstream_text(
            fixture["upstream_output"],
            turn_nonce=fixture["turn_nonce"],
            allowed_tools=fixture.get("allowed_tools", []),
            tool_schemas=fixture.get("tool_schemas", {}),
            tool_choice=fixture.get("tool_choice", "auto"),
        )
        expected = fixture["expected"]
        assert result.kind == expected["kind"], fixture["id"]
        if result.kind == "text":
            assert result.content == expected["content"], fixture["id"]
        elif result.kind == "tool_call":
            assert result.name == expected["name"], fixture["id"]
            assert result.arguments == expected["arguments"], fixture["id"]
        else:
            assert result.code == expected["code"], fixture["id"]
            assert result.reason == expected["reason"], fixture["id"]


def test_tool_envelope_is_recognized_when_cursor_adds_prose(adapter_module: ModuleType) -> None:
    """Cursor's text bridge may surround the structured Hermes envelope with prose."""
    result = adapter_module.parse_upstream_text(
        "I will inspect the files first.\n"
        "<<<HERMES_TOOL_CALL:n_prose>>>\n"
        '{"name":"read_file","arguments":{"path":"README.md"}}\n'
        "<<<END_HERMES_TOOL_CALL:n_prose>>>\n"
        "Done.",
        turn_nonce="n_prose",
        allowed_tools=["read_file"],
        tool_schemas={
            "read_file": {
                "type": "object",
                "required": ["path"],
                "properties": {"path": {"type": "string"}},
                "additionalProperties": False,
            }
        },
        tool_choice="auto",
    )

    assert result.kind == "tool_call"
    assert result.name == "read_file"
    assert result.arguments == {"path": "README.md"}


def test_chat_completion_converts_valid_tool_envelope_to_openai_tool_call(
    adapter_module: ModuleType,
) -> None:
    def upstream_response(request: dict) -> dict:
        suffix = request["messages"][-1]["content"]
        nonce = suffix.split("TURN_NONCE=", 1)[1].splitlines()[0]
        output = (
            f"<<<HERMES_TOOL_CALL:{nonce}>>>\n"
            '{"name":"calendar_search","arguments":{"date":"2026-07-26"}}\n'
            f"<<<END_HERMES_TOOL_CALL:{nonce}>>>"
        )
        return {
            "object": "chat.completion",
            "model": "auto",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": output}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    upstream = FakeUpstream(upstream_response)
    adapter = _adapter(adapter_module, upstream)
    request = {
        "model": "cursor-auto@1",
        "messages": [{"role": "user", "content": "予定を調べて"}],
        "tools": [
            {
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
        ],
        "tool_choice": "auto",
    }

    response = adapter.process_chat(request, _headers())

    assert response.status == 200
    choice = response.body["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    call = choice["message"]["tool_calls"][0]
    assert call["function"]["name"] == "calendar_search"
    assert json.loads(call["function"]["arguments"]) == {"date": "2026-07-26"}
    assert upstream.calls[0]["model"] == "auto"
    assert upstream.calls[0]["tools"] == []
    assert "HERMES_CURSOR_TOOL_PROTOCOL_VERSION=1" in upstream.calls[0]["messages"][-1]["content"]


def test_hermes_like_headers_without_idempotency_hit_upstream_once(adapter_module: ModuleType) -> None:
    """Break: adapter requiring Idempotency-Key blocks Hermes transport that omits it."""
    upstream = FakeUpstream(
        {
            "object": "chat.completion",
            "model": "auto",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
        }
    )
    adapter = _adapter(adapter_module, upstream)
    request = {"model": "cursor-auto@1", "messages": [{"role": "user", "content": "hi"}]}

    response = adapter.process_chat(request, _headers(idem=None))

    assert response.status == 200
    assert len(upstream.calls) == 1


def test_idempotency_optional_no_key_executes_twice(adapter_module: ModuleType) -> None:
    """Break: auto-generated replay keys would collapse distinct no-key requests."""
    upstream = FakeUpstream(
        {
            "object": "chat.completion",
            "model": "auto",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
        }
    )
    adapter = _adapter(adapter_module, upstream)
    request = {"model": "cursor-auto@1", "messages": [{"role": "user", "content": "hi"}]}
    headers = _headers(idem=None)

    first = adapter.process_chat(request, headers)
    second = adapter.process_chat(request, headers)

    assert first.status == 200
    assert second.status == 200
    assert len(upstream.calls) == 2


def test_idempotency_replays_same_request_and_rejects_conflict(adapter_module: ModuleType) -> None:
    upstream = FakeUpstream(
        {
            "object": "chat.completion",
            "model": "auto",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
        }
    )
    adapter = _adapter(adapter_module, upstream)
    request = {"model": "cursor-auto@1", "messages": [{"role": "user", "content": "hi"}]}

    first = adapter.process_chat(request, _headers(idem="idem-replay"))
    replay = adapter.process_chat(request, _headers(idem="idem-replay"))
    conflict = adapter.process_chat(
        {"model": "cursor-auto@1", "messages": [{"role": "user", "content": "different"}]},
        _headers(idem="idem-replay"),
    )

    assert first.body == replay.body
    assert len(upstream.calls) == 1
    assert conflict.status == 409
    assert conflict.body["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_idempotency_rejects_bad_key(adapter_module: ModuleType) -> None:
    """Break: empty/short Idempotency-Key must 400 instead of being treated as absent."""
    upstream = FakeUpstream({})
    adapter = _adapter(adapter_module, upstream)
    request = {"model": "cursor-auto@1", "messages": [{"role": "user", "content": "hi"}]}

    for bad_key in ("", "short"):
        response = adapter.process_chat(request, _headers(idem=bad_key))
        assert response.status == 400
        assert response.body["error"]["code"] == "INVALID_REQUEST"
    assert upstream.calls == []


def test_toolless_stream_yields_first_chunk_before_upstream_completes(adapter_module: ModuleType) -> None:
    """Break: buffering full upstream body before streaming breaks incremental SSE contracts."""
    gate = threading.Event()

    def upstream_response(request: dict) -> dict:
        def iterator():
            time.sleep(0.2)
            yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
            gate.wait(timeout=2)
            yield b"data: [DONE]\n\n"

        return {"_stream": adapter_module.UpstreamStream(iterator=iterator())}

    adapter = _adapter(adapter_module, FakeUpstream(upstream_response))
    request = {
        "model": "cursor-auto@1",
        "messages": [{"role": "user", "content": "stream"}],
        "stream": True,
    }

    started = time.monotonic()
    response = adapter.process_chat(request, _headers(idem=None))
    assert response.stream is not None
    first_chunk = next(response.stream.iterator)
    first_elapsed = time.monotonic() - started

    assert first_chunk.startswith(b"data:")
    assert first_elapsed < 0.35
    gate.set()
    remainder = b"".join(response.stream.iterator)
    assert b"[DONE]" in remainder


def test_toolless_stream_preserves_upstream_sse(adapter_module: ModuleType) -> None:
    upstream_sse = b'data: {"choices":[{"delta":{"content":"streamed"}}]}\n\n\ndata: [DONE]\n\n'
    upstream = FakeUpstream(_stream_response(adapter_module, [upstream_sse]))
    adapter = _adapter(adapter_module, upstream)
    request = {
        "model": "cursor-auto@1",
        "messages": [{"role": "user", "content": "stream"}],
        "stream": True,
    }

    response = adapter.process_chat(request, _headers(idem="stream-001"))

    assert response.status == 200
    assert response.stream is not None
    assert _consume_stream(response) == upstream_sse
    assert response.headers["Content-Type"] == "text/event-stream"


def test_tool_stream_buffers_protocol_and_returns_streamed_tool_call(
    adapter_module: ModuleType,
) -> None:
    """Tool protocol output must be parsed before it is exposed as streamed tool_calls."""
    closed = threading.Event()

    def upstream_response(request: dict) -> dict:
        suffix = request["messages"][-1]["content"]
        nonce = suffix.split("TURN_NONCE=", 1)[1].splitlines()[0]
        output = (
            f"<<<HERMES_TOOL_CALL:{nonce}>>>\n"
            '{"name":"calendar_search","arguments":{"date":"2026-07-26"}}\n'
            f"<<<END_HERMES_TOOL_CALL:{nonce}>>>"
        )

        def iterator():
            yield (
                "data: "
                + json.dumps({"choices": [{"delta": {"content": output[:70]}}]})
                + "\n\n"
            ).encode()
            yield (
                "data: "
                + json.dumps({"choices": [{"delta": {"content": output[70:]}}]})
                + "\n\n"
            ).encode()
            yield b"data: [DONE]\n\n"

        return {"_stream": adapter_module.UpstreamStream(iterator=iterator(), close=closed.set)}

    upstream = FakeUpstream(upstream_response)
    adapter = _adapter(adapter_module, upstream)
    request = {
        "model": "cursor-auto@1",
        "messages": [{"role": "user", "content": "予定を調べて"}],
        "stream": True,
        "tools": [
            {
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
        ],
        "tool_choice": "auto",
    }

    response = adapter.process_chat(request, _headers(idem=None))

    assert response.status == 200
    assert response.headers["Content-Type"] == "text/event-stream"
    assert response.stream is None
    events = [
        json.loads(line[5:])
        for line in response.body.splitlines()
        if line.startswith("data:") and line[5:].strip() != "[DONE]"
    ]
    tool_chunk = events[0]["choices"][0]
    assert tool_chunk["delta"]["tool_calls"][0]["function"]["name"] == "calendar_search"
    assert tool_chunk["delta"]["tool_calls"][0]["index"] == 0
    assert tool_chunk["finish_reason"] is None
    assert events[1]["choices"][0]["finish_reason"] == "tool_calls"
    assert closed.is_set()


def test_adapter_request_handler_sse_omits_content_length_and_flushes(
    adapter_module: ModuleType,
) -> None:
    """Break: SSE HTTP transport must omit Content-Length and flush per chunk in adapter.py."""
    handler, headers_sent, written, flush_count = _recording_handler(adapter_module)

    response = adapter_module.AdapterResponse(
        200,
        "",
        {"Content-Type": "text/event-stream", "Cache-Control": "no-cache"},
        stream=adapter_module.UpstreamStream(
            iterator=iter(
                [
                    b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n',
                    b"data: [DONE]\n\n",
                ]
            )
        ),
    )

    handler._send(response)

    header_names = {key.lower() for key, _ in headers_sent}
    assert "content-length" not in header_names
    assert any(key.lower() == "content-type" for key, _ in headers_sent)
    assert b"".join(written).startswith(b"data:")
    assert flush_count() >= 2


def test_adapter_request_handler_json_sets_content_length(adapter_module: ModuleType) -> None:
    """Break: non-stream JSON responses still use Content-Length for framed bodies."""
    handler, headers_sent, written, _flush_count = _recording_handler(adapter_module)

    handler._send(adapter_module.AdapterResponse(200, {"status": "ok"}, {"Content-Type": "application/json"}))

    assert any(key.lower() == "content-length" for key, _ in headers_sent)
    assert written


def test_adapter_request_handler_disconnect_aborts_upstream(adapter_module: ModuleType) -> None:
    """Break: client disconnect during SSE must abort upstream instead of buffering to completion."""
    aborted = threading.Event()

    class DisconnectingWFile:
        def write(self, data: bytes) -> None:
            if data.startswith(b"data: second"):
                raise BrokenPipeError()

        def flush(self) -> None:
            return None

    handler = adapter_module.AdapterRequestHandler.__new__(adapter_module.AdapterRequestHandler)
    handler.wfile = DisconnectingWFile()
    handler.send_response = lambda code: None
    handler.send_header = lambda key, value: None
    handler.end_headers = lambda: None

    def iterator():
        yield b"data: first\n\n"
        yield b"data: second\n\n"

    response = adapter_module.AdapterResponse(
        200,
        "",
        {"Content-Type": "text/event-stream"},
        stream=adapter_module.UpstreamStream(iterator=iterator(), close=aborted.set),
    )

    handler._send(response)

    assert aborted.is_set()


def test_classification_missing_floors_to_confidential_allows_confidential_alias(
    adapter_module: ModuleType,
) -> None:
    """Break: missing X-Hermes-Data-Classification treated as PUBLIC, denying confidential floor path."""
    upstream = FakeUpstream(
        {
            "object": "chat.completion",
            "model": "auto",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
        }
    )
    adapter = _adapter(adapter_module, upstream)
    request = {"model": "cursor-confidential@1", "messages": [{"role": "user", "content": "hi"}]}

    response = adapter.process_chat(request, _native_headers())

    assert response.status == 200
    assert len(upstream.calls) == 1


def test_classification_missing_denies_cursor_auto_with_zero_upstream(
    adapter_module: ModuleType,
) -> None:
    """Break: missing classification still allows cursor-auto@1 (PUBLIC default / no check)."""
    upstream = FakeUpstream({})
    adapter = _adapter(adapter_module, upstream)
    request = {"model": "cursor-auto@1", "messages": [{"role": "user", "content": "hi"}]}

    response = adapter.process_chat(request, _native_headers())

    assert response.status == 403
    assert response.body["error"]["code"] == "CLASSIFICATION_DENIED"
    assert upstream.calls == []


def test_classification_restricted_denies_all_cursor_aliases(
    adapter_module: ModuleType,
) -> None:
    """Break: RESTRICTED reaching Adapter still fans out to Cursor proxy."""
    upstream = FakeUpstream({})
    adapter = _adapter(adapter_module, upstream)

    for model in ("cursor-auto@1", "cursor-confidential@1"):
        response = adapter.process_chat(
            {"model": model, "messages": [{"role": "user", "content": "secret"}]},
            _headers(idem=None, classification="RESTRICTED", model_alias=model),
        )
        assert response.status == 403
        assert response.body["error"]["code"] == "CLASSIFICATION_DENIED"
    assert upstream.calls == []


def test_classification_header_cannot_expand_allowlist(adapter_module: ModuleType) -> None:
    """Break: spoofed classification header must not bypass alias allowlist."""
    upstream = FakeUpstream({})
    adapter = _adapter(adapter_module, upstream)
    request = {"model": "cursor-auto@1", "messages": [{"role": "user", "content": "hi"}]}

    response = adapter.process_chat(
        request,
        _headers(idem=None, classification="CONFIDENTIAL", model_alias="cursor-auto@1"),
    )

    assert response.status == 403
    assert response.body["error"]["code"] == "CLASSIFICATION_DENIED"
    assert upstream.calls == []


def test_jsonschema_draft2020_accepts_oneof_and_minimum(adapter_module: ModuleType) -> None:
    """Break: custom validator ignored Draft 2020-12 keywords like oneOf/minimum."""
    schema = {
        "type": "object",
        "properties": {
            "mode": {"oneOf": [{"const": "a"}, {"const": "b"}]},
            "count": {"type": "integer", "minimum": 1},
        },
        "required": ["mode", "count"],
    }
    good = {"mode": "a", "count": 2}
    bad_oneof = {"mode": "c", "count": 2}
    bad_minimum = {"mode": "a", "count": 0}

    assert adapter_module.validate_json_schema(good, schema) is None
    assert adapter_module.validate_json_schema(bad_minimum, schema) is not None
    assert adapter_module.validate_json_schema(bad_oneof, schema) is not None


def test_jsonschema_rejects_remote_ref(adapter_module: ModuleType) -> None:
    schema = {"$ref": "https://example.com/schema.json"}
    with pytest.raises(adapter_module.AdapterError) as exc:
        adapter_module._validate_tool_schema_object(schema)
    assert exc.value.code == "INVALID_REQUEST"


def test_jsonschema_error_does_not_echo_full_payload(adapter_module: ModuleType) -> None:
    secret = "super-secret-token-value"
    schema = {"type": "object", "properties": {"token": {"type": "string"}}, "required": ["token"]}
    error = adapter_module.validate_json_schema({"token": 123, "note": secret}, schema)
    assert error is not None
    assert secret not in error
    assert "type mismatch" in error


def test_max_turn_seconds_invalid_values_raise(adapter_module: ModuleType) -> None:
    """Break: silent clamp of HERMES_CURSOR_MAX_TURN_SECONDS hides misconfigured supervisors."""
    base = {"HERMES_CURSOR_ADAPTER_KEY": "adapter-secret"}
    for bad in ("0", "-1", "901", "not-a-number"):
        env = {**base, "HERMES_CURSOR_MAX_TURN_SECONDS": bad}
        with pytest.raises(ValueError):
            adapter_module.AdapterConfig.from_env(env)


@pytest.mark.parametrize(
    "extra",
    [
        {"HERMES_CURSOR_MAX_TURN_SECONDS": "900", "CURSOR_BRIDGE_TIMEOUT_MS": "300000"},
        {"HERMES_CURSOR_MAX_TURN_SECONDS": "600", "CURSOR_BRIDGE_TIMEOUT_MS": "300000"},
        {"CURSOR_BRIDGE_TIMEOUT_MS": "300000"},
    ],
)
def test_adapter_config_rejects_short_proxy_bridge_timeout(
    adapter_module: ModuleType, extra: dict[str, str]
) -> None:
    """Break: AdapterConfig.from_env ignores a proxy bridge timeout shorter than the adapter turn window."""
    env = {"HERMES_CURSOR_ADAPTER_KEY": "adapter-secret", **extra}
    with pytest.raises(ValueError, match="CURSOR_BRIDGE_TIMEOUT_MS must be at least"):
        adapter_module.AdapterConfig.from_env(env)


@pytest.mark.parametrize(
    ("extra", "expected_turn"),
    [
        ({}, 900),
        ({"HERMES_CURSOR_MAX_TURN_SECONDS": "300"}, 300),
        ({"HERMES_CURSOR_MAX_TURN_SECONDS": "300", "CURSOR_BRIDGE_TIMEOUT_MS": "300000"}, 300),
    ],
)
def test_adapter_config_resolves_paired_turn_seconds(
    adapter_module: ModuleType, extra: dict[str, str], expected_turn: int
) -> None:
    """Break: AdapterConfig.from_env does not use the shared timeout pair resolver."""
    env = {"HERMES_CURSOR_ADAPTER_KEY": "adapter-secret", **extra}
    config = adapter_module.AdapterConfig.from_env(env)
    assert config.max_turn_seconds == expected_turn


def test_adapter_and_handler_agree_on_timeout_pair(
    adapter_module: ModuleType,
    handler_module: ModuleType,
    timeout_contract_module: ModuleType,
    tmp_path: Path,
) -> None:
    """Break: adapter and proxy supervisor resolve different timeouts from the same env."""
    key_file = tmp_path / "cursor-api.key"
    key_file.write_text("cursor-secret\n", encoding="utf-8")
    env = {
        "HERMES_CURSOR_ADAPTER_KEY": "adapter-secret",
        "CURSOR_API_KEY_FILE": str(key_file),
        "PATH": "/usr/bin",
        "HERMES_CURSOR_MAX_TURN_SECONDS": "300",
    }
    pair = timeout_contract_module.resolve_timeout_pair(env)
    config = adapter_module.AdapterConfig.from_env(env)
    proxy_env = handler_module.build_proxy_env(env)
    assert config.max_turn_seconds == pair.max_turn_seconds == 300
    assert proxy_env["CURSOR_BRIDGE_TIMEOUT_MS"] == str(pair.bridge_timeout_ms) == "300000"


def test_chat_completion_rejects_raw_model_and_bad_auth(adapter_module: ModuleType) -> None:
    upstream = FakeUpstream({})
    adapter = _adapter(adapter_module, upstream)
    request = {"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]}

    raw_model = adapter.process_chat(request, _headers())
    bad_auth = adapter.process_chat(
        {"model": "cursor-auto@1", "messages": [{"role": "user", "content": "hi"}]},
        _headers("wrong", idem="idem-0002"),
    )

    assert raw_model.status == 404
    assert raw_model.body["error"]["code"] == "MODEL_NOT_FOUND"
    assert bad_auth.status == 401
    assert bad_auth.body["error"]["code"] == "AUTH_FAILED"
    assert upstream.calls == []


def test_health_reports_upstream_auth_failure(adapter_module: ModuleType) -> None:
    def upstream_response(request: dict) -> dict:
        raise adapter_module.AdapterError(401, "AUTH_FAILED", "upstream rejected key", retryable=False)

    adapter = _adapter(adapter_module, FakeUpstream(upstream_response))

    response = adapter.health()

    assert response.status == 200
    assert response.body["status"] == "error"
    assert response.body["upstream"] == "unauthorized"


def test_models_expose_only_certified_aliases(adapter_module: ModuleType) -> None:
    upstream = FakeUpstream(
        {
            "object": "list",
            "data": [{"id": "auto", "object": "model", "owned_by": "cursor"}],
        }
    )
    adapter = _adapter(adapter_module, upstream)

    response = adapter.list_models(_headers(idem="models-001"))

    assert response.status == 200
    assert [item["id"] for item in response.body["data"]] == [
        "cursor-auto@1",
        "cursor-confidential@1",
    ]
    assert all(item["owned_by"] == "cursor-adapter" for item in response.body["data"])


def test_dynamic_cursor_model_alias_is_readable_without_hex_suffix(
    adapter_module: ModuleType,
) -> None:
    """Cursor catalog models use readable Hermes aliases."""
    raw_model = "anthropic/claude-4.1-opus"
    alias = adapter_module.encode_cursor_model_alias(raw_model)

    assert alias == "cursor-model-anthropic-claude-4-1-opus@1"
    assert raw_model not in alias
    legacy_alias = "cursor-model-" + raw_model.encode("utf-8").hex() + "@1"
    assert adapter_module.decode_cursor_model_alias(legacy_alias) == raw_model


def test_dynamic_cursor_model_aliases_disambiguate_slug_collisions(
    adapter_module: ModuleType,
) -> None:
    upstream = FakeUpstream(
        {
            "object": "list",
            "data": [
                {"id": "vendor/foo.bar", "object": "model"},
                {"id": "vendor/foo-bar", "object": "model"},
            ],
        }
    )
    adapter = _adapter(adapter_module, upstream)

    response = adapter.list_models(_headers(idem="models-collision"))
    ids = [item["id"] for item in response.body["data"]]

    assert "cursor-model-vendor-foo-bar@1" in ids
    assert "cursor-model-vendor-foo-bar-2@1" in ids


def test_dynamic_cursor_model_is_listed_and_sent_upstream(
    adapter_module: ModuleType,
) -> None:
    raw_model = "anthropic/claude-4.1-opus"

    def upstream_response(request: dict) -> dict:
        if request.get("method") == "GET":
            return {
                "object": "list",
                "data": [
                    {"id": "auto", "object": "model"},
                    {"id": raw_model, "object": "model"},
                ],
            }
        return {
            "object": "chat.completion",
            "model": raw_model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
        }

    upstream = FakeUpstream(upstream_response)
    adapter = _adapter(adapter_module, upstream)
    models = adapter.list_models(_headers(idem="models-dynamic"))
    dynamic_alias = adapter_module.encode_cursor_model_alias(raw_model)

    assert models.status == 200
    model_ids = [item["id"] for item in models.body["data"]]
    assert dynamic_alias in model_ids
    legacy_alias = "cursor-model-" + raw_model.encode("utf-8").hex() + "@1"
    assert legacy_alias not in model_ids

    response = adapter.process_chat(
        {"model": dynamic_alias, "messages": [{"role": "user", "content": "hi"}]},
        _headers(idem="dynamic-model-1", classification="CONFIDENTIAL"),
    )

    assert response.status == 200
    assert [call.get("method", "POST") for call in upstream.calls] == ["GET", "POST"]
    assert upstream.calls[-1]["model"] == raw_model


def test_dynamic_cursor_model_alias_uses_display_name_but_sends_wire_id(
    adapter_module: ModuleType,
) -> None:
    def upstream_response(request: dict) -> dict:
        if request.get("method") == "GET":
            return {
                "object": "list",
                "data": [
                    {"id": "auto", "object": "model"},
                    {
                        "id": "cursor-grok-4.5-high-fast",
                        "name": "cursor-grok-4.5-low",
                        "object": "model",
                    },
                ],
            }
        return {
            "object": "chat.completion",
            "model": "cursor-grok-4.5-high-fast",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
        }

    upstream = FakeUpstream(upstream_response)
    adapter = _adapter(adapter_module, upstream)
    alias = "cursor-model-cursor-grok-4-5-low@1"

    models = adapter.list_models(_headers(idem="display-wire-models"))
    assert alias in [item["id"] for item in models.body["data"]]

    response = adapter.process_chat(
        {"model": alias, "messages": [{"role": "user", "content": "hi"}]},
        _headers(idem="display-wire-request", classification="CONFIDENTIAL"),
    )

    assert response.status == 200
    assert upstream.calls[-1]["model"] == "cursor-grok-4.5-high-fast"


def test_dynamic_cursor_alias_rejects_catalog_miss_without_post(
    adapter_module: ModuleType,
) -> None:
    raw_model = "openai/gpt-5"
    alias = adapter_module.encode_cursor_model_alias(raw_model)
    upstream = FakeUpstream(
        {
            "object": "list",
            "data": [{"id": "auto", "object": "model"}],
        }
    )
    adapter = _adapter(adapter_module, upstream)

    response = adapter.process_chat(
        {"model": alias, "messages": [{"role": "user", "content": "hi"}]},
        _headers(idem="dynamic-model-miss"),
    )

    assert response.status == 404
    assert response.body["error"]["code"] == "MODEL_NOT_FOUND"
    assert len(upstream.calls) == 2


def test_tool_choice_required_rejects_normal_text(adapter_module: ModuleType) -> None:
    upstream = FakeUpstream(
        {
            "object": "chat.completion",
            "model": "auto",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "plain"}}],
        }
    )
    adapter = _adapter(adapter_module, upstream)
    request = {
        "model": "cursor-auto@1",
        "messages": [{"role": "user", "content": "use a tool"}],
        "tools": [
            {
                "type": "function",
                "function": {"name": "calendar_search", "parameters": {"type": "object"}},
            }
        ],
        "tool_choice": "required",
    }

    response = adapter.process_chat(request, _headers(idem="required-1"))

    assert response.status == 422
    assert response.body["error"]["code"] == "TOOL_PROTOCOL_VIOLATION"
