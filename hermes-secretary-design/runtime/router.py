from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
TERMINAL_STATUSES = {"completed", "failed", "cancelled", "timed_out"}


class RouterError(RuntimeError):
    """A safe, user-visible routing failure."""


Transport = Callable[[str, str, dict[str, Any] | None], dict[str, Any]]


def _http_transport(
    method: str,
    url: str,
    body: dict[str, Any] | None,
    *,
    api_key: str | None = None,
    session_key: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if session_key:
        headers["X-Hermes-Session-Key"] = session_key
    request = Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8")
        if body is not None
        else None,
        headers=headers,
        method=method,
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = response.read().decode("utf-8")
    except (HTTPError, URLError, TimeoutError) as exc:
        raise RouterError(f"profile gateway request failed: {type(exc).__name__}") from exc
    try:
        decoded = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise RouterError("profile gateway returned invalid JSON") from exc
    if not isinstance(decoded, dict):
        raise RouterError("profile gateway returned a non-object response")
    return decoded


class ProfileInvoker:
    """Fail-closed client for Hermes' built-in multiplex Profile API."""

    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:8642",
        allowed_profiles: set[str] | frozenset[str] = frozenset({"calendar", "researcher"}),
        transport: Transport | None = None,
        api_key: str | None = None,
        timeout: float = 120.0,
        poll_interval: float = 0.5,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.allowed_profiles = frozenset(allowed_profiles)
        self._transport = transport
        self.api_key = api_key
        self.timeout = timeout
        self.poll_interval = poll_interval

    @classmethod
    def from_environment(cls) -> ProfileInvoker:
        raw_allowed = os.getenv("HERMES_ALLOWED_TARGET_PROFILES", "calendar,researcher")
        allowed = {item.strip() for item in raw_allowed.split(",") if item.strip()}
        return cls(
            base_url=os.getenv("HERMES_GATEWAY_BASE_URL", "http://127.0.0.1:8642"),
            allowed_profiles=allowed,
            api_key=os.getenv("HERMES_API_KEY") or os.getenv("API_SERVER_KEY") or None,
            timeout=float(os.getenv("HERMES_PROFILE_TIMEOUT_SECONDS", "120")),
            poll_interval=float(os.getenv("HERMES_PROFILE_POLL_INTERVAL_SECONDS", "0.5")),
        )

    def invoke(
        self,
        *,
        profile_id: str,
        task: str,
        session_key: str | None = None,
    ) -> dict[str, Any]:
        if not PROFILE_ID_RE.fullmatch(profile_id) or profile_id not in self.allowed_profiles:
            raise RouterError(f"profile is not allowed: {profile_id}")
        if not isinstance(task, str) or not task.strip():
            raise RouterError("task must be a non-empty string")
        if len(task) > 32768:
            raise RouterError("task is too long")

        run_url = f"{self.base_url}/p/{profile_id}/v1/runs"
        started = self._request("POST", run_url, {"input": task}, session_key=session_key)
        run_id = started.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            raise RouterError("profile gateway did not return a run_id")

        deadline = time.monotonic() + self.timeout
        status_url = f"{run_url}/{run_id}"
        while True:
            status = self._request("GET", status_url, None, session_key=session_key)
            state = str(status.get("status", "")).lower()
            if state in TERMINAL_STATUSES:
                if state == "completed":
                    return {
                        "success": True,
                        "profile_id": profile_id,
                        "run_id": run_id,
                        "status": state,
                        "output": status.get("output", ""),
                        "error": None,
                    }
                return {
                    "success": False,
                    "profile_id": profile_id,
                    "run_id": run_id,
                    "status": state,
                    "output": status.get("output", ""),
                    "error": {
                        "code": "RUN_FAILED" if state == "failed" else state.upper(),
                        "message": str(status.get("error", "Profile run did not complete")),
                    },
                }
            if time.monotonic() >= deadline:
                raise RouterError("profile invocation timed out")
            if self.poll_interval > 0:
                time.sleep(self.poll_interval)

    def _request(
        self,
        method: str,
        url: str,
        body: dict[str, Any] | None,
        *,
        session_key: str | None,
    ) -> dict[str, Any]:
        if self._transport is not None:
            return self._transport(method, url, body)
        return _http_transport(
            method,
            url,
            body,
            api_key=self.api_key,
            session_key=session_key,
        )
