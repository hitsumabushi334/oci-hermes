#!/usr/bin/env python3
"""Cursor integration canary for Hermes Secretary.

Default mode exercises configured loopback endpoints (or a local dry-run fake stack).
Set REAL_CURSOR=1 to run soak steps (20x chat + 20x tool) against a live Cursor account.

Logs only: request_id, model_alias, status, duration, response_bytes, estimated_usage,
error_code. Never logs bodies or secrets.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
ADAPTER_PATH = ROOT / "cursor" / "adapter.py"
BRAND_TEXT = "Claude Code、Anthropic、anthropic.com、claude.aiについて比較する。"


@dataclass(frozen=True)
class CanaryResult:
    step: str
    request_id: str
    model_alias: str
    status: int
    duration_ms: int
    response_bytes: int
    estimated_usage: int | None
    error_code: str | None


def _log(result: CanaryResult) -> None:
    payload = {
        "request_id": result.request_id,
        "model_alias": result.model_alias,
        "status": result.status,
        "duration_ms": result.duration_ms,
        "response_bytes": result.response_bytes,
        "estimated_usage": result.estimated_usage,
        "error_code": result.error_code,
        "step": result.step,
    }
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _load_adapter_module():
    spec = importlib.util.spec_from_file_location("cursor_canary_adapter", ADAPTER_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _headers(adapter_key: str, *, classification: str = "INTERNAL") -> dict[str, str]:
    # INTERNAL matches Hermes selecting cursor-auto@1 after classification.
    # Missing header floors to CONFIDENTIAL in the Adapter and would deny auto.
    return {
        "Authorization": f"Bearer {adapter_key}",
        "Content-Type": "application/json",
        "X-Hermes-Data-Classification": classification,
    }


def _request(
    *,
    step: str,
    method: str,
    url: str,
    model_alias: str,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
    stream: bool = False,
) -> CanaryResult:
    request_id = f"canary-{uuid.uuid4().hex[:12]}"
    payload = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    started = time.monotonic()
    estimated_usage: int | None = None
    error_code: str | None = None
    response_bytes = 0
    status = 0
    try:
        request = urllib.request.Request(url, data=payload, headers=headers, method=method)
        with urllib.request.urlopen(request, timeout=30.0) as response:
            status = response.status
            if stream:
                while True:
                    chunk = response.read(4096)
                    if not chunk:
                        break
                    response_bytes += len(chunk)
            else:
                raw = response.read()
                response_bytes = len(raw)
                if raw and response.headers.get_content_type() == "application/json":
                    parsed = json.loads(raw.decode("utf-8"))
                    usage = parsed.get("usage") if isinstance(parsed, dict) else None
                    if isinstance(usage, dict) and isinstance(usage.get("total_tokens"), int):
                        estimated_usage = usage["total_tokens"]
                    if isinstance(parsed, dict) and "error" in parsed:
                        error = parsed["error"]
                        if isinstance(error, dict):
                            error_code = str(error.get("code"))
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read()
        response_bytes = len(raw)
        try:
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict) and "error" in parsed:
                error = parsed["error"]
                if isinstance(error, dict):
                    error_code = str(error.get("code"))
        except json.JSONDecodeError:
            error_code = "HTTP_ERROR"
    duration_ms = int((time.monotonic() - started) * 1000)
    result = CanaryResult(
        step=step,
        request_id=request_id,
        model_alias=model_alias,
        status=status,
        duration_ms=duration_ms,
        response_bytes=response_bytes,
        estimated_usage=estimated_usage,
        error_code=error_code,
    )
    _log(result)
    return result


class _DryProxyState:
    def __init__(self) -> None:
        self.stream_delay = 0.15


class _DryProxyHandler(BaseHTTPRequestHandler):
    server: ThreadingHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        if self.path.endswith("/models"):
            body = json.dumps({"object": "list", "data": [{"id": "auto", "object": "model"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        request = json.loads(raw.decode("utf-8"))
        if request.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk = {"choices": [{"delta": {"content": "dry-stream"}}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
            self.wfile.flush()
            time.sleep(self.server.state.stream_delay)  # type: ignore[attr-defined]
            self.wfile.write(b"data: [DONE]\n\n")
            return
        messages = request.get("messages", [])
        user_text = next(
            (message.get("content", "") for message in messages if message.get("role") == "user"),
            "",
        )
        if any(message.get("role") == "tool" for message in messages):
            content = "tool-final"
        elif BRAND_TEXT in user_text:
            content = BRAND_TEXT
        elif request.get("tools"):
            suffix = messages[-1]["content"]
            nonce = suffix.split("TURN_NONCE=", 1)[1].splitlines()[0]
            content = (
                f"<<<HERMES_TOOL_CALL:{nonce}>>>\n"
                '{"name":"calendar_search","arguments":{"date":"2026-07-26"}}\n'
                f"<<<END_HERMES_TOOL_CALL:{nonce}>>>"
            )
        else:
            content = f"dry:{user_text}"
        body = {
            "choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": {"total_tokens": 12},
        }
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def _start_dry_stack(adapter_key: str) -> tuple[str, str, Callable[[], None]]:
    adapter_module = _load_adapter_module()
    proxy_port = _free_port()
    adapter_port = _free_port()
    proxy_server = ThreadingHTTPServer(("127.0.0.1", proxy_port), _DryProxyHandler)
    proxy_server.state = _DryProxyState()  # type: ignore[attr-defined]
    config = adapter_module.AdapterConfig(
        adapter_key=adapter_key,
        proxy_base_url=f"http://127.0.0.1:{proxy_port}/v1",
        host="127.0.0.1",
        port=adapter_port,
    )
    adapter_server = adapter_module.CursorAdapterHTTPServer(
        ("127.0.0.1", adapter_port),
        adapter_module.CursorAdapter(config),
    )
    proxy_thread = threading.Thread(target=proxy_server.serve_forever, daemon=True)
    adapter_thread = threading.Thread(target=adapter_server.serve_forever, daemon=True)
    proxy_thread.start()
    adapter_thread.start()

    def shutdown() -> None:
        adapter_server.shutdown()
        adapter_server.server_close()
        proxy_server.shutdown()
        proxy_server.server_close()

    proxy_base = f"http://127.0.0.1:{proxy_port}/v1"
    adapter_base = f"http://127.0.0.1:{adapter_port}/v1"
    return proxy_base, adapter_base, shutdown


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


def _run_steps(proxy_base: str, adapter_base: str, adapter_key: str, *, soak: bool) -> int:
    headers = _headers(adapter_key)
    model = "cursor-auto@1"
    failures = 0

    def record(result: CanaryResult, *, ok: Callable[[int], bool] | None = None) -> None:
        nonlocal failures
        predicate = ok or (lambda status: 200 <= status < 300)
        if not predicate(result.status):
            failures += 1

    record(
        _request(
            step="proxy_models",
            method="GET",
            url=f"{proxy_base}/models",
            model_alias=model,
            headers=headers,
        )
    )
    record(
        _request(
            step="adapter_models",
            method="GET",
            url=f"{adapter_base}/models",
            model_alias=model,
            headers=headers,
        )
    )
    record(
        _request(
            step="sync_completion",
            method="POST",
            url=f"{adapter_base}/chat/completions",
            model_alias=model,
            headers=headers,
            body={"model": model, "messages": [{"role": "user", "content": "canary-sync"}]},
        )
    )
    record(
        _request(
            step="toolless_sse",
            method="POST",
            url=f"{adapter_base}/chat/completions",
            model_alias=model,
            headers=headers,
            body={
                "model": model,
                "messages": [{"role": "user", "content": "canary-stream"}],
                "stream": True,
            },
            stream=True,
        ),
        ok=lambda status: status == 200,
    )

    tool_result = _request(
        step="tool_round_trip_call",
        method="POST",
        url=f"{adapter_base}/chat/completions",
        model_alias=model,
        headers=headers,
        body={
            "model": model,
            "messages": [{"role": "user", "content": "canary-tool"}],
            "tools": [_calendar_tool()],
            "tool_choice": "auto",
        },
    )
    record(tool_result)
    if tool_result.status == 200:
        follow_req = urllib.request.Request(
            f"{adapter_base}/chat/completions",
            data=json.dumps(
                {
                    "model": model,
                    "messages": [
                        {"role": "user", "content": "canary-tool"},
                        {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_canary_0",
                                    "type": "function",
                                    "function": {
                                        "name": "calendar_search",
                                        "arguments": json.dumps({"date": "2026-07-26"}),
                                    },
                                }
                            ],
                        },
                        {
                            "role": "tool",
                            "tool_call_id": "call_canary_0",
                            "content": json.dumps({"ok": True}),
                        },
                    ],
                    "tools": [_calendar_tool()],
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        started = time.monotonic()
        try:
            with urllib.request.urlopen(follow_req, timeout=30.0) as response:
                raw = response.read()
                status = response.status
                error_code = None
        except urllib.error.HTTPError as exc:
            status = exc.code
            raw = exc.read()
            error_code = "HTTP_ERROR"
        duration_ms = int((time.monotonic() - started) * 1000)
        follow = CanaryResult(
            step="tool_round_trip_final",
            request_id=f"canary-{uuid.uuid4().hex[:12]}",
            model_alias=model,
            status=status,
            duration_ms=duration_ms,
            response_bytes=len(raw),
            estimated_usage=None,
            error_code=error_code,
        )
        _log(follow)
        record(follow)

    record(
        _request(
            step="japanese_body",
            method="POST",
            url=f"{adapter_base}/chat/completions",
            model_alias=model,
            headers=headers,
            body={"model": model, "messages": [{"role": "user", "content": "日本語テスト"}]},
        )
    )
    brand = _request(
        step="brand_byte_preserving",
        method="POST",
        url=f"{adapter_base}/chat/completions",
        model_alias=model,
        headers=headers,
        body={"model": model, "messages": [{"role": "user", "content": BRAND_TEXT}]},
    )
    record(brand)

    if soak:
        for index in range(20):
            record(
                _request(
                    step=f"soak_chat_{index + 1}",
                    method="POST",
                    url=f"{adapter_base}/chat/completions",
                    model_alias=model,
                    headers=headers,
                    body={
                        "model": model,
                        "messages": [{"role": "user", "content": f"soak-chat-{index}"}],
                    },
                )
            )
        for index in range(20):
            record(
                _request(
                    step=f"soak_tool_{index + 1}",
                    method="POST",
                    url=f"{adapter_base}/chat/completions",
                    model_alias=model,
                    headers=headers,
                    body={
                        "model": model,
                        "messages": [{"role": "user", "content": f"soak-tool-{index}"}],
                        "tools": [_calendar_tool()],
                        "tool_choice": "auto",
                    },
                )
            )
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hermes Cursor integration canary")
    parser.add_argument(
        "--adapter-base-url",
        default=os.environ.get("HERMES_CURSOR_ADAPTER_BASE_URL", "").rstrip("/") or None,
    )
    parser.add_argument(
        "--proxy-base-url",
        default=os.environ.get("HERMES_CURSOR_PROXY_BASE_URL", "").rstrip("/") or None,
    )
    parser.add_argument(
        "--adapter-key",
        default=os.environ.get("HERMES_CURSOR_ADAPTER_KEY", "canary-adapter-key-00001"),
    )
    args = parser.parse_args(argv)

    real_cursor = os.environ.get("REAL_CURSOR", "").strip() == "1"
    shutdown: Callable[[], None] | None = None
    proxy_base = args.proxy_base_url
    adapter_base = args.adapter_base_url

    if not adapter_base:
        proxy_base, adapter_base, shutdown = _start_dry_stack(args.adapter_key)
    elif not proxy_base:
        proxy_base = os.environ.get("HERMES_CURSOR_PROXY_BASE_URL", "http://127.0.0.1:8765/v1").rstrip("/")

    try:
        failures = _run_steps(proxy_base, adapter_base, args.adapter_key, soak=real_cursor)
    finally:
        if shutdown is not None:
            shutdown()

    if failures:
        print(json.dumps({"canary": "failed", "failures": failures}, ensure_ascii=False))
        return 1
    print(json.dumps({"canary": "passed", "mode": "live" if real_cursor else "dry"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
