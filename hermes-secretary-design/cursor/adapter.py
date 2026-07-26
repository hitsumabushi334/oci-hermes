"""Hermes Cursor Adapter: policy-guarded OpenAI-compatible bridge.

The adapter owns no tool execution. It validates Hermes requests, appends the
strict Cursor tool protocol, calls cursor-api-proxy, and converts validated
text envelopes back to OpenAI tool calls.
"""

from __future__ import annotations

import base64
import importlib.util
import ipaddress
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from http.client import HTTPResponse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterable

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError


def _resolve_timeout_pair(env: Mapping[str, str]):
    module_path = Path(__file__).resolve().parent / "timeout_contract.py"
    module_name = "cursor_timeout_contract_adapter_runtime"
    module = sys.modules.get(module_name)
    if module is None:
        spec = importlib.util.spec_from_file_location(module_name, module_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load timeout contract from {module_path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
    return module.resolve_timeout_pair(dict(env))

LOGGER = logging.getLogger("hermes.cursor.adapter")

PROTOCOL_VERSION = 1
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8764
DEFAULT_PROXY_BASE_URL = "http://127.0.0.1:8765/v1"
DEFAULT_MAX_CONCURRENCY = 2
DEFAULT_IDEMPOTENCY_TTL_SECONDS = 600
DEFAULT_IDEMPOTENCY_MAX_ENTRIES = 128
DEFAULT_MAX_TURN_SECONDS = 900
MAX_TOOLS = 128
MAX_TOOL_NAME_BYTES = 128
MAX_TOOL_SCHEMA_BYTES = 256 * 1024
MAX_TOOL_ARGUMENT_BYTES = 1024 * 1024
MAX_UPSTREAM_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_IDEMPOTENCY_KEY_BYTES = 128
MIN_IDEMPOTENCY_KEY_BYTES = 8
MODEL_ALIAS_PATTERN = re.compile(r"^[a-z][a-z0-9-]*@[1-9][0-9]*$")
TOOL_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,127}$")
PROTOTYPE_KEYS = frozenset({"__proto__", "prototype", "constructor"})

CERTIFIED_MODELS: dict[str, dict[str, Any]] = {
    "cursor-auto@1": {
        "upstream_model": "auto",
        "allowed_classifications": frozenset({"PUBLIC", "INTERNAL"}),
    },
    "cursor-confidential@1": {
        "upstream_model": "auto",
        "allowed_classifications": frozenset({"PUBLIC", "INTERNAL", "CONFIDENTIAL"}),
    },
}
CLASSIFICATIONS = frozenset({"PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"})
DYNAMIC_MODEL_ALIAS_PREFIX = "cursor-model-"
LEGACY_DYNAMIC_MODEL_ALIAS_PATTERN = re.compile(r"^cursor-model-[0-9a-f]{2,1024}@1$")
READABLE_DYNAMIC_MODEL_ALIAS_PATTERN = re.compile(r"^cursor-model-[a-z0-9]+(?:-[a-z0-9]+)*@1$")
DYNAMIC_MODEL_ALIAS_PATTERN = READABLE_DYNAMIC_MODEL_ALIAS_PATTERN
MAX_CURSOR_MODEL_ID_BYTES = 512
MAX_READABLE_MODEL_ALIAS_SLUG_CHARS = 96


def _validate_cursor_model_id(raw_model: str) -> str:
    if not isinstance(raw_model, str) or not raw_model:
        raise ValueError("Cursor model id must be a non-empty string")
    encoded = raw_model.encode("utf-8")
    if len(encoded) > MAX_CURSOR_MODEL_ID_BYTES:
        raise ValueError("Cursor model id exceeds the limit")
    if any(ord(char) < 0x21 or ord(char) > 0x7E for char in raw_model):
        raise ValueError("Cursor model id contains unsupported characters")
    return raw_model


def _readable_cursor_model_slug(raw_model: str) -> str:
    normalized = _validate_cursor_model_id(raw_model)
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")
    slug = slug[:MAX_READABLE_MODEL_ALIAS_SLUG_CHARS].rstrip("-")
    return slug or "model"


def encode_cursor_model_alias(raw_model: str) -> str:
    """Return the human-readable Hermes alias for a Cursor catalog id."""
    return f"{DYNAMIC_MODEL_ALIAS_PREFIX}{_readable_cursor_model_slug(raw_model)}@1"


def _is_dynamic_cursor_model_alias(alias: str) -> bool:
    return bool(
        isinstance(alias, str)
        and (
            READABLE_DYNAMIC_MODEL_ALIAS_PATTERN.fullmatch(alias)
            or LEGACY_DYNAMIC_MODEL_ALIAS_PATTERN.fullmatch(alias)
        )
    )


def _build_cursor_model_alias_map(model_ids: Iterable[str]) -> dict[str, str]:
    """Build deterministic readable aliases, suffixing slug collisions."""
    aliases: dict[str, str] = {}
    for raw_model in sorted({_validate_cursor_model_id(model) for model in model_ids}):
        base = encode_cursor_model_alias(raw_model)
        alias = base
        suffix = 2
        while alias in aliases:
            alias = f"{base[:-2]}-{suffix}@1"
            suffix += 1
        aliases[alias] = raw_model
    return aliases


def _build_cursor_model_alias_map_from_entries(entries: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Map proxy display IDs/names to the corresponding wire model IDs."""
    aliases: dict[str, str] = {}
    normalized_entries = []
    for display_model, wire_model in entries:
        display = _validate_cursor_model_id(display_model)
        wire = _validate_cursor_model_id(wire_model)
        normalized_entries.append((display, wire))
    for display_model, wire_model in sorted(set(normalized_entries)):
        base = encode_cursor_model_alias(display_model)
        alias = base
        suffix = 2
        while alias in aliases:
            alias = f"{base[:-2]}-{suffix}@1"
            suffix += 1
        aliases[alias] = wire_model
    return aliases


def decode_cursor_model_alias(alias: str, alias_map: Mapping[str, str] | None = None) -> str:
    """Resolve a readable alias, while accepting the legacy hex format."""
    if not isinstance(alias, str) or not _is_dynamic_cursor_model_alias(alias):
        raise ValueError("invalid dynamic Cursor model alias")
    if alias_map is not None and alias in alias_map:
        return _validate_cursor_model_id(alias_map[alias])
    if not LEGACY_DYNAMIC_MODEL_ALIAS_PATTERN.fullmatch(alias):
        if READABLE_DYNAMIC_MODEL_ALIAS_PATTERN.fullmatch(alias):
            raise ValueError("readable dynamic Cursor model alias is not in the catalog")
        raise ValueError("invalid dynamic Cursor model alias")
    encoded = alias[len(DYNAMIC_MODEL_ALIAS_PREFIX) : -2]
    try:
        raw_model = bytes.fromhex(encoded).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("invalid dynamic Cursor model alias") from exc
    if raw_model.encode("utf-8").hex() != encoded:
        raise ValueError("invalid dynamic Cursor model alias")
    return _validate_cursor_model_id(raw_model)


class AdapterError(Exception):
    """An error that can be returned through the AdapterError contract."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        retryable: bool,
        reason: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retryable = retryable
        self.reason = reason or code.lower()
        self.headers = headers or {}

    def response(self) -> "AdapterResponse":
        return AdapterResponse(
            status=self.status,
            body={
                "error": {
                    "code": self.code,
                    "message": self.message,
                    "type": "adapter_error",
                    "retryable": self.retryable,
                }
            },
            headers=self.headers,
        )


@dataclass(frozen=True)
class UpstreamStream:
    iterator: Iterable[bytes]
    close: Callable[[], Any] | None = None


@dataclass(frozen=True)
class AdapterResponse:
    status: int
    body: dict[str, Any] | str
    headers: dict[str, str] = field(default_factory=dict)
    stream: UpstreamStream | None = None


@dataclass(frozen=True)
class ProtocolResult:
    kind: str
    content: str | None = None
    name: str | None = None
    arguments: dict[str, Any] | None = None
    code: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class AdapterConfig:
    adapter_key: str
    proxy_base_url: str = DEFAULT_PROXY_BASE_URL
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    idempotency_ttl_seconds: int = DEFAULT_IDEMPOTENCY_TTL_SECONDS
    idempotency_max_entries: int = DEFAULT_IDEMPOTENCY_MAX_ENTRIES
    max_turn_seconds: int = DEFAULT_MAX_TURN_SECONDS
    max_tool_calls_per_turn: int = 1
    tool_protocol_version: int = PROTOCOL_VERSION
    log_content: bool = False
    def __post_init__(self) -> None:
        if not is_loopback_host(self.host):
            raise ValueError("Adapter host must be loopback")

    @classmethod
    def from_env(cls, environ: dict[str, str] | None = None) -> "AdapterConfig":
        env = os.environ if environ is None else environ
        key_file = env.get("HERMES_CURSOR_ADAPTER_KEY_FILE")
        key = ""
        if key_file:
            key = Path(key_file).read_text(encoding="utf-8").strip()
        if not key:
            key = env.get("HERMES_CURSOR_ADAPTER_KEY", "").strip()
        if not key:
            raise ValueError("HERMES_CURSOR_ADAPTER_KEY_FILE is required")
        return cls(
            adapter_key=key,
            proxy_base_url=env.get("HERMES_CURSOR_PROXY_BASE_URL", DEFAULT_PROXY_BASE_URL).rstrip("/"),
            host=env.get("HERMES_CURSOR_ADAPTER_HOST", DEFAULT_HOST),
            port=_env_int(env, "HERMES_CURSOR_ADAPTER_PORT", DEFAULT_PORT, minimum=1, maximum=65535),
            max_concurrency=_env_int(env, "HERMES_CURSOR_MAX_CONCURRENCY", DEFAULT_MAX_CONCURRENCY, minimum=1, maximum=32),
            idempotency_ttl_seconds=_env_int(env, "HERMES_CURSOR_IDEMPOTENCY_TTL_SECONDS", DEFAULT_IDEMPOTENCY_TTL_SECONDS, minimum=1, maximum=86400),
            idempotency_max_entries=_env_int(env, "HERMES_CURSOR_IDEMPOTENCY_MAX_ENTRIES", DEFAULT_IDEMPOTENCY_MAX_ENTRIES, minimum=1, maximum=4096),
            max_turn_seconds=_resolve_timeout_pair(env).max_turn_seconds,
            max_tool_calls_per_turn=_env_int(env, "HERMES_CURSOR_MAX_TOOL_CALLS_PER_TURN", 1, minimum=1, maximum=1),
            tool_protocol_version=_env_int(env, "HERMES_CURSOR_TOOL_PROTOCOL_VERSION", PROTOCOL_VERSION, minimum=1, maximum=1),
            log_content=env.get("HERMES_CURSOR_LOG_CONTENT", "false").lower() == "true",
        )


def is_loopback_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False

def _env_int(env: dict[str, str], name: str, default: int, *, minimum: int, maximum: int) -> int:
    try:
        value = int(env.get(name, str(default)))
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant: {value}")


def _strict_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def strict_json_loads(text: str) -> Any:
    return json.loads(
        text,
        object_pairs_hook=_strict_pairs,
        parse_constant=_reject_constant,
    )


def _contains_prototype_key(value: Any) -> bool:
    if isinstance(value, dict):
        return any(key in PROTOTYPE_KEYS or _contains_prototype_key(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_contains_prototype_key(item) for item in value)
    return False


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _schema_has_remote_ref(schema: Any) -> bool:
    if isinstance(schema, dict):
        ref = schema.get("$ref")
        if isinstance(ref, str) and ("://" in ref or ref.startswith("//")):
            return True
        return any(_schema_has_remote_ref(value) for value in schema.values())
    if isinstance(schema, list):
        return any(_schema_has_remote_ref(item) for item in schema)
    return False


def _format_schema_path(path: str, error: ValidationError) -> str:
    parts = [path]
    for part in error.absolute_path:
        if isinstance(part, int):
            parts.append(f"[{part}]")
        else:
            parts.append(f".{part}")
    return "".join(parts)


def _sanitize_schema_error(error: ValidationError, path: str) -> str:
    # Errors must not echo full argument payloads or secrets.
    location = _format_schema_path(path, error)
    if error.validator == "type":
        return f"{location}: type mismatch"
    if error.validator in {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"}:
        return f"{location}: numeric constraint failed"
    if error.validator in {"oneOf", "anyOf", "allOf", "not"}:
        return f"{location}: composition failed"
    return f"{location}: schema validation failed"


def validate_json_schema(value: Any, schema: dict[str, Any], path: str = "arguments") -> str | None:
    if not isinstance(schema, dict):
        return None
    if _contains_prototype_key(value):
        return f"{path}: prototype key rejected"
    try:
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        error = next(validator.iter_errors(value), None)
    except SchemaError:
        return f"{path}: invalid schema"
    if error is None:
        return None
    return _sanitize_schema_error(error, path)


def _validate_tool_schema_object(schema: dict[str, Any]) -> None:
    if _schema_has_remote_ref(schema):
        raise AdapterError(400, "INVALID_REQUEST", "tool schema remote $ref is not allowed", retryable=False)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise AdapterError(400, "INVALID_REQUEST", "tool parameters must be a JSON schema object", retryable=False) from exc


def _tool_error(reason: str, message: str) -> ProtocolResult:
    return ProtocolResult(kind="error", code="TOOL_PROTOCOL_VIOLATION", reason=reason, content=message)


def parse_upstream_text(
    output: str,
    *,
    turn_nonce: str,
    allowed_tools: Iterable[str],
    tool_schemas: dict[str, dict[str, Any]],
    tool_choice: Any,
) -> ProtocolResult:
    if not isinstance(output, str):
        return _tool_error("invalid_output", "upstream output is not text")
    if len(output.encode("utf-8")) > MAX_UPSTREAM_OUTPUT_BYTES:
        return _tool_error("output_limit", "upstream output exceeds the protocol limit")
    text = output.strip()
    allowed = set(allowed_tools)
    start_tokens = re.findall(r"<<<HERMES_TOOL_CALL:([^>]+)>>>", text)
    end_tokens = re.findall(r"<<<END_HERMES_TOOL_CALL:([^>]+)>>>", text)
    start_token = f"<<<HERMES_TOOL_CALL:{turn_nonce}>>>"
    end_token = f"<<<END_HERMES_TOOL_CALL:{turn_nonce}>>>"
    start_index = text.find(start_token)
    end_index = text.find(end_token)

    if start_tokens or end_tokens:
        if start_tokens.count(turn_nonce) != 1 or end_tokens.count(turn_nonce) != 1:
            return _tool_error("nonce_mismatch", "tool envelope nonce mismatch")
        if len(start_tokens) != 1 or len(end_tokens) != 1:
            return _tool_error("multiple_envelopes", "multiple tool envelopes are not allowed")
        if start_index < 0 or end_index < 0 or start_index >= end_index:
            return _tool_error("content_outside_envelope", "malformed tool envelope")
        outside = text[:start_index] + text[end_index + len(end_token):]
        if "<<<HERMES_TOOL_CALL" in outside or "<<<END_HERMES_TOOL_CALL" in outside:
            return _tool_error("content_outside_envelope", "malformed tool envelope")
        body_text = text[start_index + len(start_token):end_index].strip()
    else:
        if "<<<HERMES_TOOL_CALL" in text or "<<<END_HERMES_TOOL_CALL" in text:
            return _tool_error("content_outside_envelope", "malformed tool envelope")
        if tool_choice == "required":
            return _tool_error("tool_required", "a tool call was required")
        if isinstance(tool_choice, dict):
            return _tool_error("tool_required", "the selected tool was required")
        return ProtocolResult(kind="text", content=output)

    try:
        body = strict_json_loads(body_text)
    except (ValueError, json.JSONDecodeError) as exc:
        return _tool_error("invalid_json", str(exc))
    if not isinstance(body, dict) or set(body) != {"name", "arguments"}:
        return _tool_error("invalid_body", "tool envelope body has unexpected keys")
    name = body["name"]
    arguments = body["arguments"]
    if not isinstance(name, str) or not TOOL_NAME_PATTERN.fullmatch(name):
        return _tool_error("invalid_tool_name", "invalid tool name")
    if not isinstance(arguments, dict) or _contains_prototype_key(arguments):
        return _tool_error("arguments_object", "tool arguments must be a plain object")
    if len(_json_bytes(arguments)) > MAX_TOOL_ARGUMENT_BYTES:
        return _tool_error("arguments_limit", "tool arguments exceed the protocol limit")
    if name not in allowed:
        return _tool_error("unknown_tool", "tool is not in the request allowlist")
    schema = tool_schemas.get(name, {"type": "object"})
    schema_error = validate_json_schema(arguments, schema)
    if schema_error:
        return _tool_error("arguments_schema", schema_error)
    if tool_choice == "none":
        return _tool_error("tool_choice_none", "tool calls are disabled for this request")
    if isinstance(tool_choice, dict):
        expected = tool_choice.get("function", {}).get("name")
        if expected != name:
            return _tool_error("named_tool_mismatch", "the tool does not match tool_choice")
    return ProtocolResult(kind="tool_call", name=name, arguments=arguments)


def normalize_tools(tools: Any) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    if tools is None:
        return [], {}
    if not isinstance(tools, list) or len(tools) > MAX_TOOLS:
        raise AdapterError(400, "INVALID_REQUEST", "tools must contain at most 128 entries", retryable=False)
    normalized: list[dict[str, Any]] = []
    schemas: dict[str, dict[str, Any]] = {}
    names: set[str] = set()
    for tool in tools:
        if not isinstance(tool, dict) or tool.get("type") != "function":
            raise AdapterError(400, "INVALID_REQUEST", "only function tools are supported", retryable=False)
        function = tool.get("function")
        if not isinstance(function, dict):
            raise AdapterError(400, "INVALID_REQUEST", "tool function is required", retryable=False)
        name = function.get("name")
        parameters = function.get("parameters")
        if not isinstance(name, str) or not TOOL_NAME_PATTERN.fullmatch(name):
            raise AdapterError(400, "INVALID_REQUEST", "invalid tool name", retryable=False)
        if len(name.encode("utf-8")) > MAX_TOOL_NAME_BYTES or name in names:
            raise AdapterError(400, "INVALID_REQUEST", "tool name is invalid or duplicated", retryable=False)
        if not isinstance(parameters, dict) or _contains_prototype_key(parameters):
            raise AdapterError(400, "INVALID_REQUEST", "tool parameters must be a JSON schema object", retryable=False)
        _validate_tool_schema_object(parameters)
        description = function.get("description", "")
        if not isinstance(description, str):
            raise AdapterError(400, "INVALID_REQUEST", "tool description must be text", retryable=False)
        normalized_function = {
            "name": name,
            "description": description,
            "parameters": parameters,
        }
        normalized.append({"type": "function", "function": normalized_function})
        schemas[name] = parameters
        names.add(name)
    if len(_json_bytes(normalized)) > MAX_TOOL_SCHEMA_BYTES:
        raise AdapterError(400, "INVALID_REQUEST", "tool schemas exceed 256 KiB", retryable=False)
    return normalized, schemas


def build_protocol_suffix(
    turn_nonce: str,
    tools: list[dict[str, Any]],
    tool_choice: Any,
) -> str:
    catalog = [tool["function"] for tool in tools]
    if tool_choice == "none":
        choice_rule = "Do not call a tool for this turn."
    elif tool_choice == "required":
        choice_rule = "A tool call is required for this turn."
    elif isinstance(tool_choice, dict):
        name = tool_choice.get("function", {}).get("name", "")
        choice_rule = f"Call exactly the named tool: {name}."
    else:
        choice_rule = "A tool call is optional for this turn."
    return "\n".join(
        [
            f"HERMES_CURSOR_TOOL_PROTOCOL_VERSION={PROTOCOL_VERSION}",
            f"TURN_NONCE={turn_nonce}",
            "When no tool is required, answer normally.",
            "To call exactly one tool, output exactly:",
            f"<<<HERMES_TOOL_CALL:{turn_nonce}>>>",
            '{"name":"<allowed-tool-name>","arguments":{...}}',
            f"<<<END_HERMES_TOOL_CALL:{turn_nonce}>>>",
            "Do not add prose, markdown fences, or a second call around the envelope.",
            choice_rule,
            f"ALLOWED_TOOL_CATALOG={json.dumps(catalog, ensure_ascii=False, sort_keys=True, separators=(',', ':'))}",
        ]
    )


def normalize_messages(messages: Any) -> list[dict[str, Any]]:
    if not isinstance(messages, list) or not messages:
        raise AdapterError(400, "INVALID_REQUEST", "messages must be a non-empty array", retryable=False)
    normalized: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in {"system", "user", "assistant", "tool"}:
            raise AdapterError(400, "INVALID_REQUEST", "invalid message role", retryable=False)
        copied = dict(message)
        if _contains_prototype_key(copied):
            raise AdapterError(400, "INVALID_REQUEST", "prototype keys are not accepted", retryable=False)
        if copied.get("role") == "assistant" and copied.get("tool_calls"):
            calls = copied["tool_calls"]
            if not isinstance(calls, list) or len(calls) != 1:
                raise AdapterError(400, "INVALID_REQUEST", "only one prior tool call is supported", retryable=False)
            call = calls[0]
            function = call.get("function", {}) if isinstance(call, dict) else {}
            call_id = call.get("id") if isinstance(call, dict) else None
            if not isinstance(call_id, str) or not isinstance(function, dict):
                raise AdapterError(400, "INVALID_REQUEST", "invalid prior tool call", retryable=False)
            prior = {"name": function.get("name"), "arguments": strict_json_loads(function.get("arguments", "{}"))}
            copied.pop("tool_calls", None)
            copied["content"] = (
                f"<<<HERMES_PRIOR_TOOL_CALL:{call_id}>>>\n"
                f"{json.dumps(prior, ensure_ascii=False, sort_keys=True, separators=(',', ':'))}\n"
                f"<<<END_HERMES_PRIOR_TOOL_CALL:{call_id}>>>"
            )
        elif copied.get("role") == "tool":
            call_id = copied.get("tool_call_id")
            if not isinstance(call_id, str) or not call_id:
                raise AdapterError(400, "INVALID_REQUEST", "tool_call_id is required", retryable=False)
            content = copied.get("content")
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            copied["content"] = (
                f"<<<HERMES_TOOL_RESULT:{call_id}>>>\n{json.dumps(content, ensure_ascii=False)}\n"
                f"<<<END_HERMES_TOOL_RESULT:{call_id}>>>"
            )
        normalized.append(copied)
    return normalized


def _header(headers: dict[str, str], name: str) -> str | None:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None


def _extract_bearer(headers: dict[str, str]) -> str:
    authorization = _header(headers, "Authorization") or ""
    prefix, _, token = authorization.partition(" ")
    return token if prefix.lower() == "bearer" else ""


def _error_response(error: AdapterError) -> AdapterResponse:
    return error.response()



def _iter_http_sse_chunks(response: Any) -> Iterable[bytes]:
    buffer = b""
    while True:
        line = response.readline()
        if not line:
            if buffer:
                yield buffer
            break
        buffer += line
        if buffer.endswith(b"\n\n"):
            yield buffer
            buffer = b""


def _consume_upstream_tool_stream(stream: UpstreamStream) -> str:
    """Collect an upstream SSE response before validating the Hermes tool envelope.

    Cursor receives the tool protocol as ordinary text, so the adapter cannot
    expose those bytes directly: Hermes would render the envelope instead of
    executing the tool. Tool-enabled streamed requests therefore use a bounded
    buffering phase, then return a synthesized OpenAI-compatible SSE response.
    """

    chunks: list[bytes] = []
    size = 0
    try:
        for chunk in stream.iterator:
            if not isinstance(chunk, (bytes, bytearray)):
                raise AdapterError(502, "UPSTREAM_UNAVAILABLE", "upstream stream returned invalid bytes", retryable=True)
            size += len(chunk)
            if size > MAX_UPSTREAM_OUTPUT_BYTES:
                raise AdapterError(502, "UPSTREAM_UNAVAILABLE", "upstream response exceeds the protocol limit", retryable=True)
            chunks.append(bytes(chunk))
    finally:
        if stream.close is not None:
            stream.close()
    try:
        text = b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AdapterError(502, "UPSTREAM_UNAVAILABLE", "upstream stream was not valid UTF-8", retryable=True) from exc
    return _parse_sse_content(text)


class CursorAdapter:
    def __init__(
        self,
        config: AdapterConfig,
        *,
        upstream_call: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self.config = config
        self._upstream_call = upstream_call or self._call_upstream_http
        self._semaphore = threading.BoundedSemaphore(config.max_concurrency)
        self._idempotency: OrderedDict[str, tuple[float, str, AdapterResponse]] = OrderedDict()
        self._idempotency_lock = threading.Lock()
        self._model_catalog: frozenset[str] | None = None
        self._model_alias_catalog: dict[str, str] | None = None
        self._model_catalog_lock = threading.Lock()

    def _authenticate(self, headers: dict[str, str]) -> None:
        provided = _extract_bearer(headers)
        if not hmac.compare_digest(provided, self.config.adapter_key):
            raise AdapterError(401, "AUTH_FAILED", "invalid Adapter credential", retryable=False)

    def _idempotency_fingerprint(self, request: dict[str, Any], headers: dict[str, str]) -> tuple[str | None, str]:
        key_header = _header(headers, "Idempotency-Key")
        canonical = {
            "body": request,
            "alias_header": _header(headers, "X-Hermes-Model-Alias"),
            "classification_header": _header(headers, "X-Hermes-Data-Classification"),
        }
        digest = hmac.new(self.config.adapter_key.encode("utf-8"), _json_bytes(canonical), hashlib.sha256).hexdigest()
        if key_header is None:
            return None, digest
        size = len(key_header.encode("utf-8"))
        if size < MIN_IDEMPOTENCY_KEY_BYTES or size > MAX_IDEMPOTENCY_KEY_BYTES:
            raise AdapterError(400, "INVALID_REQUEST", "Idempotency-Key must be 8-128 bytes", retryable=False)
        return key_header, digest

    def _get_cached(self, key: str, fingerprint: str) -> AdapterResponse | None:
        now = time.monotonic()
        with self._idempotency_lock:
            for old_key, (expires, _, _) in list(self._idempotency.items()):
                if expires <= now:
                    self._idempotency.pop(old_key, None)
            item = self._idempotency.get(key)
            if item is None:
                return None
            _, old_fingerprint, response = item
            if old_fingerprint != fingerprint:
                raise AdapterError(409, "IDEMPOTENCY_CONFLICT", "Idempotency-Key was reused for a different request", retryable=False)
            self._idempotency.move_to_end(key)
            return response

    def _put_cached(self, key: str, fingerprint: str, response: AdapterResponse) -> None:
        with self._idempotency_lock:
            self._idempotency[key] = (time.monotonic() + self.config.idempotency_ttl_seconds, fingerprint, response)
            self._idempotency.move_to_end(key)
            while len(self._idempotency) > self.config.idempotency_max_entries:
                self._idempotency.popitem(last=False)

    def _fetch_model_catalog(self) -> frozenset[str]:
        upstream = self._upstream_call({"method": "GET", "path": "/models"})
        data = upstream.get("data") if isinstance(upstream, dict) else None
        if not isinstance(data, list) or not data:
            raise AdapterError(502, "UPSTREAM_UNAVAILABLE", "Cursor model catalog is unavailable", retryable=True)
        model_ids: set[str] = set()
        alias_entries: list[tuple[str, str]] = []
        for entry in data:
            if not isinstance(entry, dict):
                continue
            raw_model = entry.get("id")
            if not isinstance(raw_model, str):
                continue
            try:
                wire_model = _validate_cursor_model_id(raw_model)
            except ValueError:
                continue
            model_ids.add(wire_model)
            # OMP keeps the user-facing model ID/name separate from the
            # requestModelId sent on the wire.  The pinned proxy exposes the
            # same distinction as ``name`` and ``id``.
            display_model = (
                entry.get("displayModelId")
                or entry.get("display_model_id")
                or entry.get("name")
                or entry.get("displayName")
                or wire_model
            )
            if not isinstance(display_model, str):
                display_model = wire_model
            try:
                display_model = _validate_cursor_model_id(display_model)
            except ValueError:
                display_model = wire_model
            alias_entries.append((display_model, wire_model))
        if not model_ids:
            raise AdapterError(502, "UPSTREAM_UNAVAILABLE", "Cursor model catalog is invalid", retryable=True)
        catalog = frozenset(model_ids)
        alias_catalog = _build_cursor_model_alias_map_from_entries(
            (display, wire) for display, wire in alias_entries if wire != "auto"
        )
        with self._model_catalog_lock:
            self._model_catalog = catalog
            self._model_alias_catalog = alias_catalog
        return catalog

    def _model_catalog_for_validation(self) -> frozenset[str]:
        with self._model_catalog_lock:
            catalog = self._model_catalog
        return catalog if catalog is not None else self._fetch_model_catalog()

    def _model_alias_catalog_for_validation(self) -> dict[str, str]:
        with self._model_catalog_lock:
            alias_catalog = self._model_alias_catalog
        if alias_catalog is None:
            self._fetch_model_catalog()
            with self._model_catalog_lock:
                alias_catalog = self._model_alias_catalog
        return dict(alias_catalog or {})

    def _validate_model(self, request: dict[str, Any], headers: dict[str, str]) -> tuple[str, str, set[str]]:
        model = request.get("model")
        if not isinstance(model, str):
            raise AdapterError(404, "MODEL_NOT_FOUND", "model alias is not certified", retryable=False)
        if model in CERTIFIED_MODELS:
            upstream_model = CERTIFIED_MODELS[model]["upstream_model"]
            allowed = CERTIFIED_MODELS[model]["allowed_classifications"]
        elif _is_dynamic_cursor_model_alias(model):
            alias_catalog = self._model_alias_catalog_for_validation()
            try:
                upstream_model = decode_cursor_model_alias(model, alias_catalog)
            except ValueError:
                # A model can appear after the last /models call; refresh once before
                # denying it, while still requiring authenticated catalog membership.
                self._fetch_model_catalog()
                alias_catalog = self._model_alias_catalog_for_validation()
                try:
                    upstream_model = decode_cursor_model_alias(model, alias_catalog)
                except ValueError as exc:
                    raise AdapterError(404, "MODEL_NOT_FOUND", "model alias is not certified", retryable=False) from exc
            catalog = self._model_catalog_for_validation()
            if upstream_model not in catalog:
                # Legacy aliases decode locally, but still require authenticated catalog membership.
                catalog = self._fetch_model_catalog()
            if upstream_model not in catalog:
                raise AdapterError(404, "MODEL_NOT_FOUND", "model alias is not present in the Cursor catalog", retryable=False)
            # Dynamic aliases are never allowed to silently lower the data floor.
            allowed = frozenset({"CONFIDENTIAL"})
        else:
            raise AdapterError(404, "MODEL_NOT_FOUND", "model alias is not certified", retryable=False)
        alias_header = _header(headers, "X-Hermes-Model-Alias")
        if alias_header is not None and alias_header != model:
            raise AdapterError(400, "INVALID_REQUEST", "X-Hermes-Model-Alias must equal body.model", retryable=False)
        classification = (_header(headers, "X-Hermes-Data-Classification") or "CONFIDENTIAL").upper()
        if classification not in CLASSIFICATIONS:
            raise AdapterError(400, "INVALID_REQUEST", "invalid data classification", retryable=False)
        if classification not in allowed:
            raise AdapterError(403, "CLASSIFICATION_DENIED", "model alias is not certified for this classification", retryable=False)
        return model, upstream_model, set(allowed)

    def _validate_tool_choice(self, tool_choice: Any, tool_names: set[str]) -> Any:
        if tool_choice is None:
            return "auto" if tool_names else "none"
        if isinstance(tool_choice, str) and tool_choice in {"none", "auto", "required"}:
            if tool_choice == "required" and not tool_names:
                raise AdapterError(400, "INVALID_REQUEST", "required tool_choice needs tools", retryable=False)
            return tool_choice
        if isinstance(tool_choice, dict):
            if tool_choice.get("type") != "function" or not isinstance(tool_choice.get("function"), dict):
                raise AdapterError(400, "INVALID_REQUEST", "invalid tool_choice", retryable=False)
            name = tool_choice["function"].get("name")
            if not isinstance(name, str) or name not in tool_names:
                raise AdapterError(400, "INVALID_REQUEST", "tool_choice names an unavailable tool", retryable=False)
            return {"type": "function", "function": {"name": name}}
        raise AdapterError(400, "INVALID_REQUEST", "invalid tool_choice", retryable=False)

    def _build_upstream_request(self, request: dict[str, Any], upstream_model: str, tools: list[dict[str, Any]], tool_choice: Any) -> tuple[dict[str, Any], str]:
        messages = normalize_messages(request.get("messages"))
        nonce = base64.urlsafe_b64encode(secrets.token_bytes(16)).decode("ascii").rstrip("=")
        messages.append({"role": "system", "content": build_protocol_suffix(nonce, tools, tool_choice)})
        upstream = {
            "model": upstream_model,
            "messages": messages,
            "tools": [],
            "stream": bool(request.get("stream", False)),
        }
        return upstream, nonce

    def process_chat(self, request: dict[str, Any], headers: dict[str, str]) -> AdapterResponse:
        try:
            if not isinstance(request, dict):
                raise AdapterError(400, "INVALID_REQUEST", "request body must be an object", retryable=False)
            self._authenticate(headers)
            key, fingerprint = self._idempotency_fingerprint(request, headers)
            if key is not None:
                cached = self._get_cached(key, fingerprint)
                if cached is not None:
                    return cached
            model, upstream_model, _ = self._validate_model(request, headers)
            tools, schemas = normalize_tools(request.get("tools"))
            tool_choice = self._validate_tool_choice(request.get("tool_choice"), set(schemas))
            upstream_request, nonce = self._build_upstream_request(request, upstream_model, tools, tool_choice)
            if not self._semaphore.acquire(blocking=False):
                raise AdapterError(429, "RATE_LIMITED", "Adapter concurrency limit reached", retryable=True, headers={"Retry-After": "1"})
            try:
                upstream_response = self._upstream_call(upstream_request)
            finally:
                self._semaphore.release()
            stream_body = upstream_response.get("_stream")
            if isinstance(stream_body, UpstreamStream):
                if not request.get("stream"):
                    if stream_body.close is not None:
                        stream_body.close()
                    raise AdapterError(400, "INVALID_REQUEST", "streaming is only supported for toolless requests", retryable=False)
                if not tools:
                    response = AdapterResponse(
                        200,
                        "",
                        {"Content-Type": "text/event-stream", "Cache-Control": "no-cache"},
                        stream=stream_body,
                    )
                    if key is not None:
                        self._put_cached(key, fingerprint, response)
                    return response
                upstream_response = {"content": _consume_upstream_tool_stream(stream_body)}
            content = _extract_upstream_content(upstream_response)
            parsed = parse_upstream_text(
                content,
                turn_nonce=nonce,
                allowed_tools=schemas,
                tool_schemas=schemas,
                tool_choice=tool_choice,
            )
            if parsed.kind == "error":
                raise AdapterError(422, parsed.code or "TOOL_PROTOCOL_VIOLATION", parsed.content or "tool protocol violation", retryable=False, reason=parsed.reason)
            if (
                request.get("stream")
                and not tools
                and parsed.kind == "text"
                and isinstance(upstream_response.get("_sse_body"), str)
            ):
                response = AdapterResponse(
                    200,
                    upstream_response["_sse_body"],
                    {"Content-Type": "text/event-stream", "Cache-Control": "no-cache"},
                )
            else:
                response = self._completion_response(model, request, parsed, fingerprint)
            if key is not None:
                self._put_cached(key, fingerprint, response)
            return response
        except AdapterError as exc:
            return _error_response(exc)
        except (TimeoutError, urllib.error.URLError) as exc:
            return _error_response(AdapterError(504, "UPSTREAM_TIMEOUT", str(exc), retryable=True))
        except Exception as exc:
            LOGGER.exception("Cursor Adapter request failed")
            return _error_response(AdapterError(502, "UPSTREAM_UNAVAILABLE", "Cursor upstream is unavailable", retryable=True))

    def list_models(self, headers: dict[str, str]) -> AdapterResponse:
        try:
            self._authenticate(headers)
            self._fetch_model_catalog()
            with self._model_catalog_lock:
                alias_catalog = dict(self._model_alias_catalog or {})
            aliases = list(CERTIFIED_MODELS)
            aliases.extend(sorted(alias_catalog))
            return AdapterResponse(
                200,
                {
                    "object": "list",
                    "data": [
                        {"id": alias, "object": "model", "owned_by": "cursor-adapter"}
                        for alias in aliases
                    ],
                },
            )
        except AdapterError as exc:
            return _error_response(exc)
        except Exception:
            return _error_response(AdapterError(502, "UPSTREAM_UNAVAILABLE", "Cursor model catalog is unavailable", retryable=True))

    def health(self) -> AdapterResponse:
        try:
            upstream = self._upstream_call({"method": "GET", "path": "/models"})
            ok = isinstance(upstream, dict) and isinstance(upstream.get("data"), list) and bool(upstream["data"])
            return AdapterResponse(
                200,
                {
                    "status": "ok" if ok else "degraded",
                    "upstream": "ok" if ok else "unavailable",
                    "capabilities": _capabilities(),
                },
            )
        except AdapterError as exc:
            upstream = "unauthorized" if exc.code == "AUTH_FAILED" else "unavailable"
            status = "error" if exc.code == "AUTH_FAILED" else "degraded"
            return AdapterResponse(200, {"status": status, "upstream": upstream, "capabilities": _capabilities()})
        except Exception:
            return AdapterResponse(200, {"status": "degraded", "upstream": "unavailable", "capabilities": _capabilities()})

    def _completion_response(self, model: str, request: dict[str, Any], parsed: ProtocolResult, fingerprint: str) -> AdapterResponse:
        completion_id = "chatcmpl_" + uuid.uuid4().hex
        prompt_tokens = max(1, len(_json_bytes(request.get("messages", []))) // 4)
        content = parsed.content if parsed.kind == "text" else None
        completion_text = content if content is not None else json.dumps(parsed.arguments or {}, ensure_ascii=False, separators=(",", ":"))
        completion_tokens = max(1, len(completion_text.encode("utf-8")) // 4)
        usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "estimated": True,
        }
        if parsed.kind == "tool_call":
            arguments = json.dumps(parsed.arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            call_id = f"call_{fingerprint[:16]}_0"
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {"name": parsed.name, "arguments": arguments},
                    }
                ],
            }
            finish_reason = "tool_calls"
        else:
            message = {"role": "assistant", "content": content}
            finish_reason = "stop"
        body = {
            "id": completion_id,
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
            "usage": usage,
        }
        if request.get("stream"):
            return _stream_response(body)
        return AdapterResponse(200, body)

    def _call_upstream_http(self, request: dict[str, Any]) -> dict[str, Any]:
        method = request.get("method", "POST")
        path = request.get("path", "/chat/completions")
        url = self.config.proxy_base_url + path
        data = None
        headers = {"Accept": "application/json, text/event-stream"}
        if method == "POST":
            data = _json_bytes(request)
            headers["Content-Type"] = "application/json"
        http_request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            response = urllib.request.urlopen(http_request, timeout=self.config.max_turn_seconds)
            content_type = response.headers.get("content-type", "")
            if method == "POST" and request.get("stream") and "text/event-stream" in content_type:
                return {
                    "_stream": UpstreamStream(
                        iterator=_iter_http_sse_chunks(response),
                        close=response.close,
                    )
                }
            with response:
                raw = response.read(MAX_UPSTREAM_OUTPUT_BYTES + 1)
                if len(raw) > MAX_UPSTREAM_OUTPUT_BYTES:
                    raise AdapterError(502, "UPSTREAM_UNAVAILABLE", "upstream response exceeds the limit", retryable=True)
                if "text/event-stream" in content_type:
                    decoded = raw.decode("utf-8")
                    return {
                        "content": _parse_sse_content(decoded),
                        "_sse_body": decoded,
                    }
                parsed = strict_json_loads(raw.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise AdapterError(502, "UPSTREAM_UNAVAILABLE", "upstream response is not an object", retryable=True)
                return parsed
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise AdapterError(401, "AUTH_FAILED", "Cursor proxy rejected authentication", retryable=False) from exc
            if exc.code == 404:
                raise AdapterError(404, "MODEL_NOT_FOUND", "Cursor model was not found", retryable=False) from exc
            if exc.code == 429:
                retry_after = exc.headers.get("Retry-After", "1")
                raise AdapterError(429, "RATE_LIMITED", "Cursor proxy rate limited the request", retryable=True, headers={"Retry-After": retry_after}) from exc
            raise AdapterError(502, "UPSTREAM_UNAVAILABLE", "Cursor proxy returned an upstream error", retryable=True) from exc
        except TimeoutError as exc:
            raise AdapterError(504, "UPSTREAM_TIMEOUT", "Cursor proxy timed out", retryable=True) from exc


def _capabilities() -> dict[str, Any]:
    return {"text": True, "streaming": True, "tool_calls": True, "vision": False, "max_tool_calls_per_turn": 1}


def _extract_upstream_content(response: dict[str, Any]) -> str:
    if isinstance(response.get("content"), str):
        return response["content"]
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        raise AdapterError(502, "UPSTREAM_UNAVAILABLE", "Cursor proxy returned no completion", retryable=True)
    message = choices[0].get("message", {})
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise AdapterError(502, "UPSTREAM_UNAVAILABLE", "Cursor proxy returned invalid content", retryable=True)
    return content


def _parse_sse_content(text: str) -> str:
    chunks: list[str] = []
    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            continue
        try:
            event = strict_json_loads(payload)
        except (ValueError, json.JSONDecodeError):
            continue
        choices = event.get("choices", []) if isinstance(event, dict) else []
        if choices and isinstance(choices[0], dict):
            delta = choices[0].get("delta", {})
            if isinstance(delta, dict) and isinstance(delta.get("content"), str):
                chunks.append(delta["content"])
    return "".join(chunks)


def _stream_response(body: dict[str, Any]) -> AdapterResponse:
    choice = body["choices"][0]
    message = choice["message"]
    events: list[str] = []
    if message.get("tool_calls"):
        tool_calls = []
        for index, tool_call in enumerate(message["tool_calls"]):
            streamed_tool_call = dict(tool_call)
            streamed_tool_call.setdefault("index", index)
            tool_calls.append(streamed_tool_call)
        events.append(
            "data: "
            + json.dumps(
                {
                    "id": body["id"],
                    "object": "chat.completion.chunk",
                    "created": body["created"],
                    "model": body["model"],
                    "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": tool_calls}, "finish_reason": None}],
                },
                ensure_ascii=False,
            )
            + "\n\n"
        )
    else:
        events.append(
            "data: "
            + json.dumps(
                {
                    "id": body["id"],
                    "object": "chat.completion.chunk",
                    "created": body["created"],
                    "model": body["model"],
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": message.get("content") or ""}, "finish_reason": None}],
                },
                ensure_ascii=False,
            )
            + "\n\n"
        )
    events.append(
        "data: "
        + json.dumps(
            {"id": body["id"], "object": "chat.completion.chunk", "created": body["created"], "model": body["model"], "choices": [{"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]}], "usage": body["usage"]},
            ensure_ascii=False,
        )
        + "\n\n"
    )
    events.append("data: [DONE]\n\n")
    return AdapterResponse(200, "".join(events), {"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})


class AdapterRequestHandler(BaseHTTPRequestHandler):
    server: "CursorAdapterHTTPServer"

    def log_message(self, format: str, *args: Any) -> None:
        LOGGER.info("adapter_http %s", format % args)

    def _send(self, response: AdapterResponse) -> None:
        if response.stream is not None:
            self.send_response(response.status)
            content_type = response.headers.get("Content-Type", "text/event-stream")
            self.send_header("Content-Type", content_type)
            for key, value in response.headers.items():
                if key.lower() not in {"content-type", "content-length"}:
                    self.send_header(key, value)
            self.end_headers()
            try:
                for chunk in response.stream.iterator:
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionAbortedError):
                if response.stream.close is not None:
                    response.stream.close()
            return
        if isinstance(response.body, str):
            payload = response.body.encode("utf-8")
            content_type = response.headers.get("Content-Type", "application/json")
        else:
            payload = json.dumps(response.body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            content_type = response.headers.get("Content-Type", "application/json")
        self.send_response(response.status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        for key, value in response.headers.items():
            if key.lower() not in {"content-type", "content-length"}:
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)

    def _headers(self) -> dict[str, str]:
        return {key: value for key, value in self.headers.items()}

    def do_GET(self) -> None:
        if self.path in {"/health", "/v1/health"}:
            self._send(self.server.adapter.health())
            return
        if self.path == "/v1/models":
            self._send(self.server.adapter.list_models(self._headers()))
            return
        self._send(AdapterError(404, "INVALID_REQUEST", "not found", retryable=False).response())

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self._send(AdapterError(404, "INVALID_REQUEST", "not found", retryable=False).response())
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 4 * 1024 * 1024:
                raise AdapterError(400, "INVALID_REQUEST", "request body size is invalid", retryable=False)
            raw = self.rfile.read(length).decode("utf-8")
            body = strict_json_loads(raw)
            if not isinstance(body, dict):
                raise AdapterError(400, "INVALID_REQUEST", "request body must be an object", retryable=False)
            response = self.server.adapter.process_chat(body, self._headers())
        except AdapterError as exc:
            response = exc.response()
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
            response = AdapterError(400, "INVALID_REQUEST", str(exc), retryable=False).response()
        self._send(response)


class CursorAdapterHTTPServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], adapter: CursorAdapter) -> None:
        self.adapter = adapter
        super().__init__(address, AdapterRequestHandler)


def serve(config: AdapterConfig) -> None:
    server = CursorAdapterHTTPServer((config.host, config.port), CursorAdapter(config))
    LOGGER.info("Hermes Cursor Adapter listening on %s:%s", config.host, config.port)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    serve(AdapterConfig.from_env())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
