"""Host observation provider for ``secretary_ops``.

Reads only fixed sources: ``/proc`` load and memory, ``shutil.disk_usage`` of
``$HERMES_HOME``, the tail of ``$HERMES_HOME/logs/gateway.log``, and the
state printed by the fixed argv ``hermes gateway status``. Arbitrary paths and
commands are never accepted; the plugin redacts every value before it
reaches a model.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

MAX_LOG_LINES = 100
# Only this many trailing bytes of gateway.log are read per call, so cost does
# not grow with the log's total history.
LOG_TAIL_MAX_BYTES = 256 * 1024
GATEWAY_STATUS_ARGV = [os.environ.get("HERMES_BIN", "hermes"), "gateway", "status"]
_GATEWAY_HEALTH = {"running": "healthy", "starting": "degraded", "stopped": "unhealthy"}


class HostObserver:
    """Callable ``(kind, args) -> mapping`` matching ``set_status_provider``."""

    def __init__(
        self,
        *,
        hermes_home: str | Path,
        gateway_status: Callable[[], Mapping[str, Any]],
        proc_root: str | Path = "/proc",
        log_path: str | Path | None = None,
    ) -> None:
        self._home = Path(hermes_home)
        self._proc = Path(proc_root)
        self._gateway_status = gateway_status
        self._log = Path(log_path) if log_path is not None else self._home / "logs" / "gateway.log"

    def __call__(self, kind: str, args: dict[str, Any]) -> dict[str, Any]:
        if kind == "health":
            return self._health()
        if kind == "metrics":
            return self._metrics(args.get("names"))
        if kind == "logs":
            return self._logs(args.get("limit", 50))
        raise ValueError("unknown observation kind")

    def _health(self) -> dict[str, Any]:
        try:
            state = str(self._gateway_status().get("state", "")).strip().lower()
        except Exception:
            return {"success": False, "status": "unknown"}
        status = _GATEWAY_HEALTH.get(state)
        if status is None:
            return {"success": False, "status": "unknown"}
        return {"success": True, "status": status, "gateway": state}

    def _metrics(self, names: Any) -> dict[str, Any]:
        metrics: dict[str, Any] = {}
        try:
            fields = (self._proc / "loadavg").read_text(encoding="utf-8").split()
            metrics["load_1m"], metrics["load_5m"], metrics["load_15m"] = (
                float(fields[0]),
                float(fields[1]),
                float(fields[2]),
            )
        except (OSError, ValueError, IndexError):
            pass
        try:
            meminfo = _parse_meminfo((self._proc / "meminfo").read_text(encoding="utf-8"))
            if "MemTotal" in meminfo:
                metrics["memory_total_bytes"] = meminfo["MemTotal"]
            if "MemAvailable" in meminfo:
                metrics["memory_available_bytes"] = meminfo["MemAvailable"]
        except OSError:
            pass
        try:
            usage = shutil.disk_usage(self._home)
            metrics["disk_total_bytes"] = usage.total
            metrics["disk_free_bytes"] = usage.free
            metrics["disk_used_ratio"] = round(usage.used / usage.total, 4) if usage.total else 0.0
        except OSError:
            pass
        if isinstance(names, list):
            wanted = {str(name) for name in names}
            metrics = {key: value for key, value in metrics.items() if key in wanted}
        if not metrics:
            return {"success": False, "status": "unknown", "metrics": {}}
        return {"success": True, "status": "completed", "metrics": metrics}

    def _logs(self, limit: Any) -> dict[str, Any]:
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise ValueError("limit must be an integer")
        count = max(1, min(limit, MAX_LOG_LINES))
        try:
            with self._log.open("rb") as stream:
                size = stream.seek(0, os.SEEK_END)
                start = max(0, size - LOG_TAIL_MAX_BYTES)
                stream.seek(start)
                window = stream.read().decode("utf-8", errors="replace")
        except OSError:
            return {"success": False, "status": "unknown", "entries": []}
        lines = window.splitlines()
        if start > 0 and lines:
            # The window usually starts mid-line; never return that fragment.
            lines = lines[1:]
        return {"success": True, "status": "completed", "entries": lines[-count:]}


def _parse_meminfo(text: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            factor = 1024 if len(parts) > 1 and parts[1].lower() == "kb" else 1
            values[key.strip()] = int(parts[0]) * factor
    return values


def _run_fixed(argv: list[str]) -> tuple[int, str]:
    completed = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    return completed.returncode, completed.stdout


def hermes_gateway_status(
    *, run: Callable[[list[str]], tuple[int, str]] = _run_fixed
) -> dict[str, str]:
    """Map ``hermes gateway status`` output (0.21.6 wording) to a gateway state.

    The CLI has no JSON flag; it prints ``Gateway is running`` or
    ``Gateway is not running``. Anything else is ``unknown``.
    """
    _code, out = run(list(GATEWAY_STATUS_ARGV))
    text = out.lower()
    if "gateway is not running" in text:
        return {"state": "stopped"}
    if "gateway is running" in text:
        return {"state": "running"}
    return {"state": "unknown"}
