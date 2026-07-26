#!/usr/bin/env python3
"""Live, content-free acceptance evidence for the installed Cursor Direct plugin."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

COMPOSER_ALIAS = "cursor-model-composer-2-5@1"
GROK_LOW_ALIAS = "cursor-model-cursor-grok-4-5-low@1"
BASE_URL = "http://127.0.0.1:8764"
ANSI_RE = re.compile(r"\x1b(?:[@-_][0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
FORBIDDEN_DIAGNOSTIC_FIELDS = {
    "prompt",
    "content",
    "arguments",
    "result",
    "token",
    "access_token",
    "refresh_token",
    "request_model_id",
    "model_display_id",
}


class AcceptanceFailure(RuntimeError):
    pass


def _read_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
        if not match:
            continue
        values[match.group(1)] = match.group(2).strip().strip("\"'")
    return values


def _json_request(path: str, *, token: str | None = None, timeout: float = 30.0) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(f"{BASE_URL}{path}", headers=headers, method="GET")
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _stream_probe(
    *,
    token: str,
    model: str,
    prompt: str,
    timeout: float,
) -> dict[str, Any]:
    payload = {
        "model": model,
        "stream": True,
        "messages": [{"role": "user", "content": prompt}],
        "tools": [],
        "hermes_session_id": f"acceptance-direct-{time.time_ns()}",
    }
    request = Request(
        f"{BASE_URL}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    chunks: list[str] = []
    arrivals: list[float] = []
    models: set[str] = set()
    done = False
    try:
        with urlopen(request, timeout=timeout) as response:
            for raw_line in response:
                line = raw_line.decode("utf-8").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    done = True
                    break
                event = json.loads(data)
                if "error" in event:
                    code = event["error"].get("code")
                    raise AcceptanceFailure(f"{model} stream error: {code}")
                if isinstance(event.get("model"), str):
                    models.add(event["model"])
                for choice in event.get("choices", []):
                    content = choice.get("delta", {}).get("content")
                    if isinstance(content, str) and content:
                        chunks.append(content)
                        arrivals.append(time.perf_counter())
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            code = json.loads(body).get("error", {}).get("code")
        except json.JSONDecodeError:
            code = None
        raise AcceptanceFailure(f"{model} returned HTTP {exc.code}: {code}") from exc

    text = "".join(chunks)
    if not done:
        raise AcceptanceFailure(f"{model} stream ended without [DONE]")
    if not text.strip():
        raise AcceptanceFailure(f"{model} returned an empty successful response")
    if models != {model}:
        raise AcceptanceFailure(f"{model} SSE identity mismatch")
    return {
        "status": "non_empty",
        "content_chunks": len(chunks),
        "response_chars": len(text),
        "first_to_last_chunk_ms": (
            round((arrivals[-1] - arrivals[0]) * 1000, 3)
            if len(arrivals) > 1
            else 0.0
        ),
        "response_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }


def _run_hermes(
    *,
    executable: Path,
    cwd: Path,
    prompt: str,
    timeout: float,
) -> dict[str, Any]:
    command = [
        str(executable),
        "chat",
        "-q",
        prompt,
        "--provider",
        "cursor",
        "-m",
        COMPOSER_ALIAS,
        "-t",
        "hermes-cli",
        "--max-turns",
        "8",
        "--ignore-rules",
        "--cli",
        "--source",
        "cursor-direct-acceptance",
    ]
    child_env = dict(os.environ)
    child_env.update(
        {
            "NO_COLOR": "1",
            "TERM": "dumb",
            "PYTHONUNBUFFERED": "1",
            "HERMES_ACCEPT_HOOKS": "1",
        }
    )
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=child_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        shell=False,
    )
    if process.stdout is None:
        raise AcceptanceFailure("Hermes stdout pipe was not created")

    output_parts: list[bytes] = []
    arrivals: list[float] = []

    def read_output() -> None:
        while True:
            chunk = os.read(process.stdout.fileno(), 4096)
            if not chunk:
                return
            output_parts.append(chunk)
            arrivals.append(time.perf_counter())

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    try:
        return_code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        raise AcceptanceFailure("Hermes non-interactive run timed out") from exc
    finally:
        reader.join(timeout=5)

    output = b"".join(output_parts).decode("utf-8", errors="replace")
    output = ANSI_RE.sub("", output)
    if return_code != 0:
        raise AcceptanceFailure(
            f"Hermes non-interactive run failed with exit code {return_code}"
        )
    return {
        "return_code": return_code,
        "output": output,
        "output_chars": len(output),
        "stdout_os_chunks": len(output_parts),
        "stdout_first_to_last_ms": (
            round((arrivals[-1] - arrivals[0]) * 1000, 3)
            if len(arrivals) > 1
            else 0.0
        ),
        "output_sha256": hashlib.sha256(output.encode("utf-8")).hexdigest(),
    }


def _read_diagnostics(path: Path, start_offset: int) -> list[dict[str, Any]]:
    if not path.is_file():
        raise AcceptanceFailure("Cursor diagnostics file was not created")
    records: list[dict[str, Any]] = []
    with path.open("rb") as stream:
        stream.seek(start_offset)
        for raw_line in stream:
            if not raw_line.strip():
                continue
            records.append(json.loads(raw_line.decode("utf-8")))
    return records


def _validate_diagnostics(
    records: list[dict[str, Any]],
    composer_binding: str,
) -> dict[str, Any]:
    for record in records:
        forbidden = FORBIDDEN_DIAGNOSTIC_FIELDS.intersection(record)
        if forbidden:
            raise AcceptanceFailure(
                f"diagnostic record contains forbidden fields: {sorted(forbidden)}"
            )

    selected = [
        record
        for record in records
        if record.get("event") == "model_selected"
        and record.get("model_alias") == COMPOSER_ALIAS
    ]
    if len(selected) < 2:
        raise AcceptanceFailure("Composer 2.5 was not selected for both Hermes runs")

    by_correlation: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        correlation = record.get("correlation_id")
        if isinstance(correlation, str):
            by_correlation.setdefault(correlation, []).append(record)

    composer_correlations = [
        by_correlation.get(record["correlation_id"], []) for record in selected
    ]
    model_bound_count = 0
    for correlated in composer_correlations:
        bound = [
            item
            for item in correlated
            if item.get("event") == "model_bound"
            and item.get("model_alias") == COMPOSER_ALIAS
        ]
        if len(bound) != 1:
            raise AcceptanceFailure("Composer wire-model binding was not observed once")
        if bound[0].get("model_binding_sha256") != composer_binding:
            raise AcceptanceFailure("Composer alias resolved to an unexpected wire model")
        model_bound_count += 1

    streaming = next(
        (
            correlated
            for correlated in composer_correlations
            if sum(item.get("event") == "content_chunk" for item in correlated) >= 2
        ),
        None,
    )
    if streaming is None:
        raise AcceptanceFailure("Composer response did not stream multiple content chunks")

    tool_flow = next(
        (
            correlated
            for correlated in composer_correlations
            if any(
                item.get("event") == "tool_requested"
                and item.get("tool_name") == "read_file"
                for item in correlated
            )
            and any(
                item.get("event") == "tool_result_received"
                and item.get("tool_name") == "read_file"
                for item in correlated
            )
        ),
        None,
    )
    if tool_flow is None:
        raise AcceptanceFailure("Hermes read_file tool round-trip was not observed")
    unexpected_tools = {
        item.get("tool_name")
        for item in records
        if item.get("event") == "tool_requested"
        and item.get("tool_name") != "read_file"
    }
    if unexpected_tools:
        raise AcceptanceFailure(f"unexpected tool requests: {sorted(unexpected_tools)}")

    stream_times = [
        float(item["monotonic_ms"])
        for item in streaming
        if item.get("event") == "content_chunk"
    ]
    return {
        "composer_model_selections": len(selected),
        "composer_wire_bindings_verified": model_bound_count,
        "stream_content_chunks": len(stream_times),
        "stream_first_to_last_ms": round(stream_times[-1] - stream_times[0], 3),
        "hermes_tool_name": "read_file",
        "tool_requested": True,
        "tool_result_received": True,
        "unexpected_tools": [],
        "forbidden_fields_present": False,
    }


def run_acceptance(
    *,
    hermes_home: Path,
    workspace: Path,
    evidence_file: Path,
    timeout: float,
) -> dict[str, Any]:
    executable = (
        hermes_home / "hermes-agent" / "venv" / "Scripts" / "hermes.exe"
    )
    plugin_manifest = (
        hermes_home / "plugins" / "model-providers" / "cursor" / "plugin.yaml"
    )
    if not executable.is_file() or not plugin_manifest.is_file():
        raise AcceptanceFailure("Hermes executable or installed Cursor plugin is missing")
    if not re.search(
        r"(?m)^version:\s*2\.0\.0\s*$",
        plugin_manifest.read_text(encoding="utf-8"),
    ):
        raise AcceptanceFailure("installed Cursor plugin is not version 2.0.0")

    env_values = _read_dotenv(hermes_home / ".env")
    key_file = Path(env_values.get("HERMES_CURSOR_DIRECT_KEY_FILE", ""))
    diagnostics_file = Path(
        env_values.get(
            "HERMES_CURSOR_DIRECT_DIAGNOSTICS_FILE",
            str(hermes_home / "logs" / "cursor-direct.jsonl"),
        )
    )
    if not key_file.is_file():
        raise AcceptanceFailure("Cursor Direct local key file is missing")
    token = key_file.read_text(encoding="utf-8").strip()
    if not token:
        raise AcceptanceFailure("Cursor Direct local key file is empty")
    diagnostics_offset = diagnostics_file.stat().st_size if diagnostics_file.exists() else 0

    text_run = _run_hermes(
        executable=executable,
        cwd=workspace,
        prompt=(
            "Do not call tools. Reply in Japanese with one paragraph of at least "
            "40 words explaining why incremental streaming improves reliability."
        ),
        timeout=timeout,
    )

    marker = f"HERMES_DIRECT_TOOL_{time.time_ns()}"
    marker_file = workspace / ".cursor-direct-acceptance-marker.txt"
    marker_file.write_text(marker, encoding="utf-8")
    try:
        tool_run = _run_hermes(
            executable=executable,
            cwd=workspace,
            prompt=(
                "You must call the read_file tool exactly once for the absolute file "
                f"{marker_file}. Do not use terminal or any other tool. "
                "Then reply with the exact file content and nothing else."
            ),
            timeout=timeout,
        )
    finally:
        marker_file.unlink(missing_ok=True)
    if marker not in tool_run["output"]:
        raise AcceptanceFailure("Hermes tool result marker is absent from final output")

    health = _json_request("/health", token=token, timeout=timeout)
    if (
        health.get("service") != "hermes-cursor-direct"
        or health.get("protocol_version") != 1
        or health.get("status") != "healthy"
    ):
        raise AcceptanceFailure("Cursor Direct health identity mismatch")
    catalog = _json_request("/v1/models", token=token, timeout=timeout)
    model_entries = [
        entry
        for entry in catalog.get("data", [])
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    ]
    model_ids = {entry["id"] for entry in model_entries}
    model_bindings = {
        entry["id"]: entry.get("binding_sha256") for entry in model_entries
    }
    for required in (COMPOSER_ALIAS, GROK_LOW_ALIAS):
        if required not in model_ids:
            raise AcceptanceFailure(f"required model Alias is missing: {required}")
        if not re.fullmatch(r"[a-f0-9]{64}", str(model_bindings.get(required, ""))):
            raise AcceptanceFailure(f"model binding digest is missing: {required}")
    if any(not model.startswith("cursor-model-") or not model.endswith("@1") for model in model_ids):
        raise AcceptanceFailure("raw Cursor model ID escaped the bridge catalog")

    grok = _stream_probe(
        token=token,
        model=GROK_LOW_ALIAS,
        prompt="Reply with exactly the text GROK_LOW_NONEMPTY.",
        timeout=timeout,
    )
    if grok.get("status") != "non_empty":
        raise AcceptanceFailure("Grok 4.5 low did not produce non-empty content")
    diagnostics = _validate_diagnostics(
        _read_diagnostics(diagnostics_file, diagnostics_offset),
        model_bindings[COMPOSER_ALIAS],
    )

    result = {
        "status": "passed",
        "plugin_version": "2.0.0",
        "health": {
            "service": health["service"],
            "protocol_version": health["protocol_version"],
            "build": health.get("build"),
        },
        "catalog": {
            "model_count": len(model_ids),
            "composer_2_5_present": True,
            "grok_4_5_low_present": True,
            "raw_wire_ids_exposed": False,
        },
        "hermes_noninteractive": {
            "command_mode": "hermes chat -q --cli",
            "provider": "cursor",
            "model": COMPOSER_ALIAS,
            "text": {key: value for key, value in text_run.items() if key != "output"},
            "tool": {
                **{key: value for key, value in tool_run.items() if key != "output"},
                "marker_seen": True,
            },
        },
        "bridge_diagnostics": diagnostics,
        "grok_4_5_low": grok,
    }
    evidence_file.parent.mkdir(parents=True, exist_ok=True)
    evidence_file.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--hermes-home",
        type=Path,
        default=Path(r"C:\Users\issho\AppData\Local\hermes"),
    )
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument(
        "--evidence-file",
        type=Path,
        default=Path(r"C:\tmp\cursor-direct-acceptance.json"),
    )
    parser.add_argument("--timeout", type=float, default=180.0)
    args = parser.parse_args()
    try:
        result = run_acceptance(
            hermes_home=args.hermes_home.resolve(),
            workspace=args.workspace.resolve(),
            evidence_file=args.evidence_file.resolve(),
            timeout=args.timeout,
        )
    except (AcceptanceFailure, OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
