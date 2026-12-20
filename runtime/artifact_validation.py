from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from typing import Any

from runtime.redact import (
    contains_secret_text,
    is_credential_key,
    iter_credential_assignments,
)

DOCUMENT_MIME_TYPES = {
    ".md": "text/markdown", ".txt": "text/plain", ".csv": "text/csv", ".json": "application/json",
}
_SHORT_SECRET_KEY = re.compile(r"(?:AWS_SECRET_ACCESS_KEY|DISCORD_BOT_TOKEN|.*API[_-]?KEY)", re.IGNORECASE)
_ASSIGNMENT_CHAR = re.compile(r"""[^\s"',;}\]]""")
_RESTRICTED = re.compile(r"\bRESTRICTED\b", re.IGNORECASE)
_NEGATIVE_NUMBER = re.compile(r"-[0-9]+(?:\.[0-9]+)?")
_TOKEN_USAGE_HEADERS = {
    "input_tokens", "output_tokens", "total_tokens", "prompt_tokens", "completion_tokens", "token_count",
    "cached_tokens", "cached_input_tokens", "cache_read_tokens", "cache_write_tokens",
    "cache_creation_input_tokens", "cache_read_input_tokens", "reasoning_tokens",
}
_RESERVED_NAME = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", re.IGNORECASE)


def sensitive_artifact_text(text: str) -> bool:
    return bool(
        _RESTRICTED.search(text) or contains_secret_text(text)
        or any(
            _SHORT_SECRET_KEY.fullmatch(key) and _ASSIGNMENT_CHAR.match(text, start)
            for key, start in iter_credential_assignments(text)
        )
    )


def validate_artifact_filename(value: Any) -> str:
    if (
        not isinstance(value, str) or not value or len(value) > 255
        or value != value.strip() or len(value.encode("utf-8")) > 255
        or value.startswith(".") or ".." in value
        or any(char in '/\\:*?"<>|' or unicodedata.category(char).startswith("C") for char in value)
    ):
        raise ValueError("invalid artifact filename")
    stem = value.split(".", 1)[0].rstrip().lower()
    if (
        _RESERVED_NAME.fullmatch(stem) or stem in {
            "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "credentials", "secrets",
            "authorized_keys", "known_hosts",
        }
        or set(value.lower().split(".")[1:]) & {"pem", "key", "pfx", "p12", "env"}
        or sensitive_artifact_text(value)
    ):
        raise ValueError("reserved or sensitive artifact filename")
    return value


def _reject_json_constant(_: str) -> None:
    raise ValueError("invalid JSON artifact")


def _credential_cell(cell: str) -> bool:
    return cell.strip() not in ("", "[REDACTED]")


def _validate_json_text(value: Any) -> None:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str) and ("\x00" in item or sensitive_artifact_text(item)):
            raise ValueError("artifact has sensitive or invalid text")
        if isinstance(item, dict):
            for key, child in item.items():
                pending.append(key)
                if isinstance(child, str) and sensitive_artifact_text(f"{key}={child}"):
                    raise ValueError("artifact has sensitive text")
                pending.append(child)
        elif isinstance(item, list):
            pending.extend(item)


def validate_document(payload: bytes, mime_type: str, *, sanitize_csv: bool = False) -> bytes:
    text = payload.decode("utf-8")
    if sensitive_artifact_text(text) or any(
        unicodedata.category(char) == "Cc" and char not in "\n\r\t" for char in text
    ):
        raise ValueError("artifact has sensitive or invalid text")
    if mime_type == "application/json":
        _validate_json_text(json.loads(text, parse_constant=_reject_json_constant))
    if mime_type == "text/csv":
        result = io.StringIO(newline="")
        writer = csv.writer(result)
        rows = csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)
        credential_columns = None
        for row in rows:
            if not row:
                if sanitize_csv:
                    writer.writerow(row)
                continue
            if credential_columns is None:
                credential_columns = [
                    key not in _TOKEN_USAGE_HEADERS and is_credential_key(key)
                    for key in (header.strip().lower() for header in row)
                ]
            elif any(
                sensitive and _credential_cell(cell)
                for sensitive, cell in zip(credential_columns, row, strict=False)
            ):
                raise ValueError("artifact has sensitive text")
            safe_row = []
            for cell in row:
                if sensitive_artifact_text(cell):
                    raise ValueError("artifact has sensitive text")
                value = cell.lstrip(" \ufeff")
                if value.startswith(("=", "+", "-", "@", "\t", "\r")) and not _NEGATIVE_NUMBER.fullmatch(value):
                    cell = "'" + cell
                safe_row.append(cell)
            if sanitize_csv:
                writer.writerow(safe_row)
            elif safe_row != row:
                raise ValueError("artifact contains unsafe CSV cells")
        if sanitize_csv:
            return result.getvalue().encode("utf-8")
    return payload
