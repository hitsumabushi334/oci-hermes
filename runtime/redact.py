"""Shared credential redaction for tool/observer output.

Used by plugins that already depend on the runtime package (secretary_ops)
and by librarian sync error paths. Keep this module stdlib-only so plugins
can import it without pulling heavier runtime modules.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any

_KEYWORDS = (
    r"authorization|cookie|token|secret|passw(?:or)?d|api[_-]?key|"
    r"access[_-]?key|private[_-]?key"
)
_ASSIGNMENT = re.compile(
    rf"(?i)([a-z0-9_-]*(?:{_KEYWORDS})[a-z0-9_-]*[\"']?\s*[:=]\s*[\"']?)(?![a-z][a-z0-9_-]*\s+\[REDACTED\])([^\s\"',;]{{6,}})"
)
# Preserve the scheme but mask the entire credential, including Digest attributes.
_AUTHORIZATION = re.compile(
    r'''(?i)(\bauthorization["']?\s*[:=]\s*["']?[a-z][a-z0-9_-]*\s+)'''
    r'''((?:[a-z][a-z0-9_-]*\s*=\s*(?:\\".*?\\"|"[^"]*"|'[^']*'|[^\s,"'{}]+)(?:,\s*)?)+|[^\s"',;{}]+)'''
)
# A Cookie header carries several name=value credentials; mask its whole value.
# A JSON-quoted header value ends at its closing quote; a raw header runs to the
# end of the line, including quoted cookie values.
_COOKIE_HEADER = re.compile(
    r'''(?i)(\b(?:set-)?cookie["']?\s*:\s*)("[^"\r\n]*=[^"\r\n]*"|'[^'\r\n]*=[^'\r\n]*'|[^\r\n"'=]+=[^\r\n]+)'''
)
_JWT_TOKEN = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
_TOKEN_PATTERNS = (
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    # JWT-like: three base64url segments separated by dots.
    _JWT_TOKEN,
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
# https://user:pass@host/... or https://token@host/...
_URL_USERINFO = re.compile(r"(?i)(https?://)([^/@\s]+@)")

_CREDENTIAL_KEY = re.compile(_KEYWORDS, re.IGNORECASE)
_KEY_RUN = re.compile(r"[a-z0-9_-]+", re.IGNORECASE)
_ASSIGNMENT_CANDIDATE = re.compile(
    r"""(?i)(?<![a-z0-9_-])([a-z0-9_-]++)["']?\s*+[:=]\s*+["']?"""
)
_ASSIGNMENT_VALUE = re.compile(r"""(?![a-zA-Z][a-zA-Z0-9_-]*+\s++\[REDACTED\])[^\s"',;]{6}""")
_AUTHORIZATION_VALUE = re.compile(
    r"""(?i)\bauthorization["']?\s*+[:=]\s*+["']?[a-z][a-z0-9_-]*+\s++(?!\[REDACTED\])[^\s"',;{}]"""
)
_COOKIE_START = re.compile(r"""(?i)\b(?:set-)?cookie["']?\s*+:\s*+""")
_COOKIE_END = {
    '"': re.compile(r'["=\r\n]'),
    "'": re.compile(r"['=\r\n]"),
    "": re.compile(r"""["'=\r\n]"""),
}
_URL_CREDENTIAL = re.compile(r"(?i)https?://[^/@\s]++@")
_BASE64URL_RUN = re.compile(r"[A-Za-z0-9_-]+")
_JWT_START = re.compile(r"\beyJ[A-Za-z0-9_-]")


def iter_credential_assignments(text: str) -> Iterator[tuple[str, int]]:
    for match in _ASSIGNMENT_CANDIDATE.finditer(text):
        key = match.group(1)
        if _CREDENTIAL_KEY.search(key):
            yield key, match.end()


def is_credential_key(key: str) -> bool:
    return _KEY_RUN.fullmatch(key) is not None and _CREDENTIAL_KEY.search(key) is not None


def _contains_cookie_value(text: str) -> bool:
    ends: dict[str, re.Match[str] | None] = {}
    for match in _COOKIE_START.finditer(text):
        start = match.end()
        if start == len(text):
            return False
        quote = text[start] if text[start] in ('"', "'") else ""
        start += bool(quote)
        previous = ends.get(quote)
        if quote not in ends or (previous is not None and previous.start() < start):
            ends[quote] = _COOKIE_END[quote].search(text, start)
        end = ends[quote]
        if end is not None and end[0] == "=" and (
            quote or (end.start() > start and text[end.end():end.end() + 1] not in ("", "\r", "\n"))
        ):
            return True
    return False


def _contains_jwt(text: str) -> bool:
    previous = None
    first = second = False
    for segment in _BASE64URL_RUN.finditer(text):
        joined = previous is not None and text[previous.end():segment.start()] == "."
        if joined and second and segment[0].strip("-"):
            return True
        second = joined and first
        first = _JWT_START.search(text, segment.start(), segment.end()) is not None
        previous = segment
    return False


def contains_secret_text(text: str) -> bool:
    """Detect credential shapes without retrying at each character of a key."""
    if not text:
        return False
    return bool(
        _AUTHORIZATION_VALUE.search(text)
        or _contains_cookie_value(text)
        or _URL_CREDENTIAL.search(text)
        or any(_ASSIGNMENT_VALUE.match(text, start) for _, start in iter_credential_assignments(text))
        or _contains_jwt(text)
        or any(pattern.search(text) for pattern in _TOKEN_PATTERNS if pattern is not _JWT_TOKEN)
    )


def redact_text(value: str) -> str:
    """Mask credential-shaped substrings in a single text blob."""
    text = str(value or "")
    text = _AUTHORIZATION.sub(r"\1[REDACTED]", text)
    text = _COOKIE_HEADER.sub(r"\1[REDACTED]", text)
    text = _URL_USERINFO.sub(r"\1[REDACTED]@", text)
    for pattern in _TOKEN_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    text = _ASSIGNMENT.sub(r"\1[REDACTED]", text)
    return text


def redact_value(value: Any) -> Any:
    """Recursively redact strings inside mappings/lists."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {str(key): redact_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_value(item) for item in value[:100]]
    return value
