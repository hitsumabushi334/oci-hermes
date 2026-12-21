from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import threading
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from runtime.redact import contains_secret_text

_FORMATS = FormatChecker()
_RFC3339 = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?"
    r"(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


@_FORMATS.checks("date-time", raises=ValueError)
def _is_date_time(value: Any) -> bool:
    return isinstance(value, str) and _RFC3339.fullmatch(value) is not None and bool(
        datetime.fromisoformat(value.upper())
    )

_SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "working-memory.schema.json"
_VALIDATOR = Draft202012Validator(
    json.loads(_SCHEMA.read_text(encoding="utf-8")),
    format_checker=_FORMATS,
)
_BAD_ESCAPE = re.compile(r"~(?![01])")
_INDEX = re.compile(r"0|[1-9][0-9]{0,3}")
_MAX_BYTES = 64 * 1024


def empty_memory() -> dict[str, Any]:
    return {"entities": [], "relations": [], "focus": [], "current_goal": None}


def _validate(memory: dict[str, Any]) -> str:
    encoded = json.dumps(memory, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > _MAX_BYTES or not _VALIDATOR.is_valid(memory):
        raise ValueError("invalid working memory")
    if "RESTRICTED" in encoded or contains_secret_text(encoded):
        raise ValueError("restricted working memory")
    ids = {entity["id"] for entity in memory["entities"]}
    if len(ids) != len(memory["entities"]) or not ids.issuperset(memory["focus"]) or any(
        relation["source"] not in ids or relation["target"] not in ids
        for relation in memory["relations"]
    ):
        raise ValueError("invalid working memory references")
    return encoded


def _index(container: list[Any], token: str, *, add: bool = False) -> int:
    if add and token == "-":
        return len(container)
    if not _INDEX.fullmatch(token):
        raise ValueError("invalid patch array index")
    index = int(token)
    if index >= len(container) + int(add):
        raise ValueError("patch array index out of bounds")
    return index


def _members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def apply_patch(memory: dict[str, Any], raw: str) -> dict[str, Any]:
    if len(raw.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("working memory patch too large")
    operations = json.loads(raw, object_pairs_hook=_members)
    if not isinstance(operations, list) or len(operations) > 50:
        raise ValueError("invalid working memory patch")
    result = deepcopy(memory)
    for operation in operations:
        if not isinstance(operation, dict):
            raise ValueError("invalid working memory operation")
        op, path = operation.get("op"), operation.get("path")
        fields = {"op", "path"} if op == "remove" else {"op", "path", "value"}
        if op not in ("add", "replace", "remove") or set(operation) != fields:
            raise ValueError("unsupported working memory operation")
        if not isinstance(path, str) or not path.startswith("/") or _BAD_ESCAPE.search(path):
            raise ValueError("invalid working memory path")
        tokens = [token.replace("~1", "/").replace("~0", "~") for token in path.split("/")[1:]]
        if tokens[0] not in empty_memory() or len(tokens) > 5:
            raise ValueError("invalid working memory path")
        node: Any = result
        for token in tokens[:-1]:
            if isinstance(node, list):
                node = node[_index(node, token)]
            elif isinstance(node, dict) and token in node:
                node = node[token]
            else:
                raise ValueError("missing working memory path")
        key = tokens[-1]
        if isinstance(node, list):
            index = _index(node, key, add=op == "add")
            if op == "add":
                node.insert(index, operation["value"])
            elif op == "replace":
                node[index] = operation["value"]
            else:
                del node[index]
        elif isinstance(node, dict) and (op == "add" or key in node):
            if op == "remove":
                del node[key]
            else:
                node[key] = operation["value"]
        else:
            raise ValueError("missing working memory path")
    _validate(result)
    return result


class Store:
    def __init__(self, path: Path | None = None) -> None:
        self._lock = threading.Lock()
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(path, os.O_CREAT | os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or (
                    os.name != "nt" and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600)
                ):
                    raise ValueError("working memory database must be private")
            finally:
                os.close(fd)
        self._db = sqlite3.connect(path or ":memory:", check_same_thread=False, timeout=0)
        with self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS working_memory "
                "(lane TEXT PRIMARY KEY, version INTEGER NOT NULL, document TEXT NOT NULL)"
            )

    def snapshot(self, lane: tuple[str, ...]) -> tuple[int, dict[str, Any]]:
        with self._lock:
            row = self._db.execute(
                "SELECT version, document FROM working_memory WHERE lane = ?", (json.dumps(lane),)
            ).fetchone()
        if row is None:
            return (0, empty_memory())
        version, document = row
        memory = json.loads(document)
        _validate(memory)
        return (version, memory)

    def commit(self, lane: tuple[str, ...], version: int, memory: dict[str, Any]) -> bool:
        document = _validate(memory)
        key = json.dumps(lane)
        with self._lock, self._db:
            if version == 0:
                cursor = self._db.execute(
                    "INSERT INTO working_memory VALUES (?, 1, ?) ON CONFLICT(lane) DO NOTHING", (key, document)
                )
            else:
                cursor = self._db.execute(
                    "UPDATE working_memory SET version = version + 1, document = ? WHERE lane = ? AND version = ?",
                    (document, key, version),
                )
            return cursor.rowcount == 1

    def close(self) -> None:
        with self._lock:
            self._db.close()
