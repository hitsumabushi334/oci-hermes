from __future__ import annotations

"""Persona rendering: restyle user-facing text without changing its facts."""

import json
import logging
import os
import re
import unicodedata
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from runtime.config import load_models_doc, resolve_service_model_block

DESIGN_ROOT = Path(__file__).resolve().parents[1]
PERSONA_SERVICE_ID = "persona"
PERSONA_SOUL_PATH = DESIGN_ROOT / "services" / "persona" / "SOUL.md"
PERSONA_SKILL_PATH = (
    DESIGN_ROOT / "services" / "persona" / "skills" / "japanese-tech-writing" / "SKILL.md"
)
REQUEST_TIMEOUT_SECONDS = 25.0

logger = logging.getLogger("oci_hermes.persona")

_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_TIME_RE = re.compile(r"\b\d{2}:\d{2}\b")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_FENCE_RE = re.compile(r"```[\s\S]*?```")
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
_DIGIT_GROUP_RE = re.compile(r"(?<=\d),(?=\d{3})")

# Markers whose presence flips the meaning of a status report.  The set of
# negative/failure markers must survive unchanged, and success/approval markers
# absent from the original must not appear.
_NEGATIVE_MARKERS = (
    "ません",
    "ない",
    "未",
    "失敗",
    "エラー",
    "拒否",
    "否認",
    "取消",
    "キャンセル",
    "不可",
)
_POSITIVE_MARKERS = (
    "承認済",
    "完了",
    "成功",
    "済み",
    "送信しました",
    "送信されています",
)
_RESTRICTED_MARKER = "RESTRICTED"


def protected_spans(text: str) -> set[str]:
    """Return exact substrings that must survive persona rewriting."""
    if not text:
        return set()
    spans: set[str] = set()
    for pattern in (_DATE_RE, _TIME_RE, _INLINE_CODE_RE, _URL_RE, _FENCE_RE):
        spans.update(match.group(0) for match in pattern.finditer(text))
    return spans


def _numbers(text: str) -> Counter[str]:
    normalized = _DIGIT_GROUP_RE.sub("", unicodedata.normalize("NFKC", text))
    return Counter(_NUMBER_RE.findall(normalized))


def _markers(text: str, markers: tuple[str, ...]) -> set[str]:
    normalized = unicodedata.normalize("NFKC", text)
    return {marker for marker in markers if marker in normalized}


def facts_preserved(original: str, rewritten: str) -> bool:
    """Return True only when a rewrite keeps spans, numbers and polarity."""
    if any(span not in rewritten for span in protected_spans(original)):
        return False
    if _numbers(original) != _numbers(rewritten):
        return False
    if _markers(original, _NEGATIVE_MARKERS) != _markers(rewritten, _NEGATIVE_MARKERS):
        return False
    introduced = _markers(rewritten, _POSITIVE_MARKERS) - _markers(original, _POSITIVE_MARKERS)
    return not introduced


class PersonaRenderer:
    def __init__(
        self,
        complete: Callable[[str, str], str],
        *,
        soul: str,
        skill: str,
    ) -> None:
        self._complete = complete
        self._soul = soul
        self._skill = skill

    def render(self, text: str) -> str:
        if not text:
            return text
        if _RESTRICTED_MARKER in text:
            logger.info("persona_render_skipped reason=restricted")
            return text
        try:
            rewritten = self._complete(f"{self._soul}\n\n{self._skill}", text)
        except Exception as exc:
            logger.warning("persona_render_skipped reason=model_error error=%s", type(exc).__name__)
            return text
        if not isinstance(rewritten, str) or not rewritten.strip():
            logger.warning("persona_render_skipped reason=empty_output")
            return text
        if not facts_preserved(text, rewritten):
            logger.warning("persona_render_skipped reason=facts_changed")
            return text
        return rewritten

    @classmethod
    def from_environment(cls) -> PersonaRenderer:
        models = load_models_doc()
        block = resolve_service_model_block(PERSONA_SERVICE_ID, models)
        if block["api_mode"] != "codex_responses":
            raise RuntimeError(f"persona provider api_mode {block['api_mode']!r} is not supported")
        provider = models["providers"][block["provider"]]
        api_key_env = str(provider.get("api_key_env") or "").strip()
        api_key = os.environ.get(api_key_env, "").strip() if api_key_env else ""
        if not api_key:
            raise RuntimeError(f"{api_key_env or 'provider api_key_env'} is required for persona")
        url = f"{block['base_url'].rstrip('/')}/responses"
        model = block["default"]

        def complete(system: str, user: str) -> str:
            payload = {"model": model, "instructions": system, "input": user}
            request = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                    body = json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                # The upstream body may echo request headers; never surface it.
                raise RuntimeError(f"persona completion failed: HTTP {exc.code}") from None
            return _response_text(body)

        return cls(
            complete,
            soul=PERSONA_SOUL_PATH.read_text(encoding="utf-8"),
            skill=PERSONA_SKILL_PATH.read_text(encoding="utf-8"),
        )


def _response_text(body: Any) -> str:
    if isinstance(body, dict):
        direct = body.get("output_text")
        if isinstance(direct, str):
            return direct
        parts: list[str] = []
        for item in body.get("output") or []:
            if not isinstance(item, dict):
                continue
            for content in item.get("content") or []:
                if isinstance(content, dict) and content.get("type") == "output_text":
                    parts.append(str(content.get("text") or ""))
        if parts:
            return "".join(parts)
    raise RuntimeError("persona completion missing output text")


_RENDERER_HOOK: PersonaRenderer | None = None


def set_renderer(renderer: PersonaRenderer | None) -> None:
    """Process-wide hook: Hermes may load the plugin module more than once."""
    global _RENDERER_HOOK
    _RENDERER_HOOK = renderer


def get_renderer() -> PersonaRenderer:
    global _RENDERER_HOOK
    if _RENDERER_HOOK is None:
        _RENDERER_HOOK = PersonaRenderer.from_environment()
    return _RENDERER_HOOK


def render_or_original(text: str) -> str:
    """Render with the shared renderer; any setup failure returns the input."""
    try:
        return get_renderer().render(text)
    except Exception as exc:
        logger.warning("persona_render_skipped reason=setup_error error=%s", type(exc).__name__)
        return text
