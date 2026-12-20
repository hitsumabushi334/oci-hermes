"""Shared credential redactor."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime.redact import contains_secret_text, redact_text  # noqa: E402


@pytest.mark.parametrize(
    "line",
    [
        "Cookie: session=abcdef123456; csrf=uvwxyz123456",
        "set-cookie: sid=abcdef123456; Path=/; HttpOnly, refresh=uvwxyz123456",
        '{"Cookie": "session=abcdef123456; csrf=uvwxyz123456", "status": 200}',
        'Set-Cookie: sid="abcdef123456"; Path=/; other="uvwxyz123456"',
        "Cookie: a='abcdef123456'; b=uvwxyz123456",
    ],
)
def test_every_cookie_in_a_cookie_header_is_redacted(line: str) -> None:
    redacted = redact_text(line)
    assert "abcdef123456" not in redacted
    assert "uvwxyz123456" not in redacted
    assert contains_secret_text(line)


def test_text_after_a_json_cookie_value_survives() -> None:
    redacted = redact_text('{"Cookie": "a=abcdef123456; b=uvwxyz123456", "status": 200}')
    assert '"status": 200' in redacted


def test_secret_detector_handles_long_identifiers_and_still_detects_credentials() -> None:
    plain = "a" * 200_000
    assert not contains_secret_text(plain)
    assert contains_secret_text(f"{plain}_secret=abcdef123456")
    assert not contains_secret_text("authorization=Bearer [REDACTED]")
