#!/usr/bin/env python3
"""Content-free canary for the direct Cursor AgentService bridge."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_BASE_URL = "http://127.0.0.1:8764"
DEFAULT_MODEL = "cursor-model-composer-2-5@1"


class CanaryFailure(RuntimeError):
    pass


def _json_request(
    base_url: str,
    path: str,
    *,
    token: str | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float,
) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    data = None
    method = "GET"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        method = "POST"
    request = Request(f"{base_url.rstrip('/')}{path}", data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise CanaryFailure(f"{path} returned HTTP {exc.code}: {body[:300]}") from exc
    except (OSError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise CanaryFailure(f"{path} failed: {exc}") from exc


def _stream_chat(
    base_url: str,
    token: str,
    model: str,
    timeout: float,
) -> dict[str, Any]:
    payload = {
        "model": model,
        "stream": True,
        "messages": [
            {
                "role": "user",
                "content": (
                    "Reply with a short sentence containing the three words "
                    "alpha, beta, and gamma in that order. Do not call tools."
                ),
            }
        ],
        "tools": [],
        "hermes_session_id": f"cursor-direct-canary-{time.time_ns()}",
    }
    request = Request(
        f"{base_url.rstrip('/')}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    chunks: list[str] = []
    event_models: set[str] = set()
    arrivals: list[float] = []
    done = False
    try:
        with urlopen(request, timeout=timeout) as response:
            content_type = response.headers.get_content_type()
            if content_type != "text/event-stream":
                raise CanaryFailure(f"unexpected content type: {content_type}")
            for raw_line in response:
                line = raw_line.decode("utf-8").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    done = True
                    break
                event = json.loads(data)
                if isinstance(event.get("model"), str):
                    event_models.add(event["model"])
                for choice in event.get("choices", []):
                    content = choice.get("delta", {}).get("content")
                    if isinstance(content, str) and content:
                        chunks.append(content)
                        arrivals.append(time.perf_counter())
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise CanaryFailure(f"chat returned HTTP {exc.code}: {body[:300]}") from exc
    except (OSError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise CanaryFailure(f"stream failed: {exc}") from exc

    text = "".join(chunks)
    if not done:
        raise CanaryFailure("stream ended without [DONE]")
    if not text.strip():
        raise CanaryFailure("stream produced an empty assistant response")
    if len(chunks) < 2:
        raise CanaryFailure(f"response was buffered into {len(chunks)} content chunk")
    if event_models != {model}:
        raise CanaryFailure(f"stream model mismatch: {sorted(event_models)!r}")
    return {
        "content_chunks": len(chunks),
        "first_to_last_chunk_ms": round((arrivals[-1] - arrivals[0]) * 1000, 3),
        "model": model,
        "response_chars": len(text),
        "done": done,
    }


def run_canary(base_url: str, key_file: Path, model: str, timeout: float) -> dict[str, Any]:
    token = key_file.read_text(encoding="utf-8").strip()
    if not token:
        raise CanaryFailure("local bridge key file is empty")

    health = _json_request(base_url, "/health", token=token, timeout=timeout)
    expected_health = {
        "service": "hermes-cursor-direct",
        "protocol_version": "1",
        "status": "healthy",
    }
    for field, expected in expected_health.items():
        if health.get(field) != expected:
            raise CanaryFailure(f"health {field} mismatch: {health.get(field)!r}")

    catalog = _json_request(base_url, "/v1/models", token=token, timeout=timeout)
    model_ids = {
        entry.get("id")
        for entry in catalog.get("data", [])
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    }
    if model not in model_ids:
        raise CanaryFailure(f"model alias is absent from catalog: {model}")
    if any(not item.startswith("cursor-model-") or not item.endswith("@1") for item in model_ids):
        raise CanaryFailure("catalog exposed a raw Cursor wire model ID")

    stream = _stream_chat(base_url, token, model, timeout)
    return {
        "status": "passed",
        "service": health["service"],
        "build": health.get("build"),
        "catalog_models": len(model_ids),
        "stream": stream,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--timeout", type=float, default=120.0)
    args = parser.parse_args()
    try:
        result = run_canary(args.base_url, args.key_file, args.model, args.timeout)
    except (CanaryFailure, OSError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
