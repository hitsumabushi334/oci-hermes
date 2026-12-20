from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from typing import Any

import requests

from runtime.discord_media import contains_media_directive
from runtime.redact import contains_secret_text

logger = logging.getLogger("oci_hermes.router")
_TOOL_ICONS = {
    "calendar_list_events": "📅",
    "secretary_current_datetime": "🕒",
    "web_search": "🔍",
    "web_extract": "🌐",
}
_BRIDGE_TOOLS = {"tool_search", "tool_describe", "tool_call"}
_CURSOR = " ▉"
_REASONING_OPEN = re.compile(r"<(?:think|reasoning)(?:\s+[^<>]*)?>", re.I)
_REASONING_ATTRS_PENDING = re.compile(r"<(?:think|reasoning)\s+[^<>]*\Z", re.I)
_REASONING_TAGS = ("<think", "<reasoning")


def _without_pending_reasoning_tag(text: str) -> str:
    start = text.rfind("<")
    if start >= 0:
        suffix = text[start:]
        if (
            any(tag.startswith(suffix.lower()) for tag in _REASONING_TAGS)
            or _REASONING_ATTRS_PENDING.fullmatch(suffix)
        ):
            return text[:start]
    return text


class DiscordStream:
    def __init__(self, target: str, token: str, *, clock=time.monotonic) -> None:
        self.url = f"https://discord.com/api/v10/channels/{target}/messages"
        self.headers = {"Authorization": f"Bot {token}"}
        self.clock = clock
        self.message_id: str | None = None
        self.next_edit = 0.0
        self.last_content = ""
        self.tools: deque[str] = deque(maxlen=6)
        self.partial = ""
        self.hide_partial = False
        self.disabled = False
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._pending = ""
        self._generation = 0

    def _request(self, method: str, content: str = "") -> requests.Response | None:
        url = self.url + (f"/{self.message_id}" if method != "POST" else "")
        body = {"content": content, "allowed_mentions": {"parse": []}}
        try:
            response = requests.request(
                method, url, headers=self.headers, json=body if method != "DELETE" else None,
                timeout=3, allow_redirects=False,
            )
        except requests.RequestException:
            logger.warning("router_discord_stream_failed method=%s", method)
            return None
        if 200 <= response.status_code < 300 or (method == "DELETE" and response.status_code == 404):
            return response
        logger.warning("router_discord_stream_failed method=%s status=%d", method, response.status_code)
        return None

    def on_event(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._on_event(event)

    def _on_event(self, event: dict[str, Any]) -> None:
        if self.disabled:
            return
        if event.get("type") == "tool_use":
            name = event.get("name")
            if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", name) or name in _BRIDGE_TOOLS:
                return
            self.tools.append(f"{_TOOL_ICONS.get(name, '⚙️')} {name}…")
            self.partial = ""
            self.hide_partial = False
        elif event.get("type") == "text":
            delta = event.get("text")
            if not isinstance(delta, str) or self.hide_partial:
                return
            self.partial += delta
            if contains_media_directive(self.partial) or contains_secret_text(self.partial):
                self.hide_partial = True
                self.partial = ""
            else:
                opening = _REASONING_OPEN.search(self.partial)
                if opening is not None:
                    self.hide_partial = True
                    self.partial = self.partial[:opening.start()]
                else:
                    visible = _without_pending_reasoning_tag(self.partial)
                    if len(self.partial) - len(visible) >= 4000:
                        self.hide_partial = True
                        self.partial = visible
                self.partial = self.partial[-4000:]
        else:
            return
        partial = _without_pending_reasoning_tag(self.partial).strip()
        if partial and "[SILENT]".startswith(partial):
            partial = ""
        progress = "\n".join(f"-# {tool}" for tool in self.tools)
        content = "\n\n".join(part for part in (progress, partial) if part)
        content = content[:1800] + _CURSOR if content else ""
        if not content or content == self.last_content:
            self._cancel_pending()
            return
        delay = self.next_edit - self.clock()
        if delay > 0:
            self._pending = content
            if self._timer is None:
                self._timer = threading.Timer(delay, self._flush_pending, (self._generation,))
                self._timer.daemon = True
                self._timer.start()
            return
        self._cancel_pending()
        self._publish(content)

    def _cancel_pending(self) -> None:
        self._pending = ""
        if self._timer is not None:
            self._generation += 1
            self._timer.cancel()
            self._timer = None

    def _flush_pending(self, generation: int) -> None:
        with self._lock:
            if generation != self._generation or self._timer is None:
                return
            content = self._pending
            self._cancel_pending()
            self._publish(content)

    def _publish(self, content: str) -> None:
        self.next_edit = self.clock() + 1
        if self.message_id is None:
            response = self._request("POST", content)
            try:
                message_id = response.json()["id"] if response is not None else ""
            except (ValueError, KeyError, TypeError):
                message_id = ""
            if not isinstance(message_id, str) or not message_id.isascii() or not message_id.isdigit():
                self.disabled = True
                return
            self.message_id = message_id
        elif self._request("PATCH", content) is None:
            self.disabled = True
            return
        self.last_content = content

    def finish(self, content: str) -> bool:
        with self._lock:
            self._cancel_pending()
            self.disabled = True
            if self.message_id is None or self._request("PATCH", content) is None:
                return False
            self.message_id = None
            return True

    def discard(self) -> None:
        with self._lock:
            self._cancel_pending()
            self.disabled = True
            if self.message_id is not None:
                self._request("DELETE")
                self.message_id = None
