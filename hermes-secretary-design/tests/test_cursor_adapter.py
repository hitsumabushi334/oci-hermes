from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parents[1]
ADAPTER_PATH = ROOT / "cursor" / "adapter.py"
FIXTURES_PATH = ROOT / "cursor" / "protocol-fixtures.json"


@pytest.fixture
def adapter_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hermes_cursor_adapter_test", ADAPTER_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["hermes_cursor_adapter_test"] = module
    spec.loader.exec_module(module)
    return module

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


def _headers(key: str = "adapter-secret", idem: str = "idem-0001") -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", "Idempotency-Key": idem}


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

def test_toolless_stream_preserves_upstream_sse(adapter_module: ModuleType) -> None:
    upstream_sse = "data: {\"choices\":[{\"delta\":{\"content\":\"streamed\"}}]}\n\ndata: [DONE]\n\n"
    upstream = FakeUpstream({"content": "streamed", "_sse_body": upstream_sse})
    adapter = _adapter(adapter_module, upstream)
    request = {
        "model": "cursor-auto@1",
        "messages": [{"role": "user", "content": "stream"}],
        "stream": True,
    }

    response = adapter.process_chat(request, _headers(idem="stream-001"))

    assert response.status == 200
    assert response.body == upstream_sse
    assert response.headers["Content-Type"] == "text/event-stream"


def test_chat_completion_rejects_raw_model_and_bad_auth(adapter_module: ModuleType) -> None:
    upstream = FakeUpstream({})
    adapter = _adapter(adapter_module, upstream)
    request = {"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]}

    raw_model = adapter.process_chat(request, _headers())
    bad_auth = adapter.process_chat(
        {"model": "cursor-auto@1", "messages": [{"role": "user", "content": "hi"}]},
        _headers("wrong", "idem-0002"),
    )

    assert raw_model.status == 404
    assert raw_model.body["error"]["code"] == "MODEL_NOT_FOUND"
    assert bad_auth.status == 401
    assert bad_auth.body["error"]["code"] == "AUTH_FAILED"
    assert upstream.calls == []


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
