"""Foreground Cursor runtime supervisor for Hermes CLI and Gateway use.

The Gateway hook owns this lifecycle in-process.  The CLI provider starts this
module as a detached foreground child when CLI autostart is enabled, so the
proxy and Adapter remain alive after the provider catalog request returns.
"""

from __future__ import annotations

import importlib.util
import os
import signal
import sys
import threading
import time
from pathlib import Path


HOOK_DIR = Path(__file__).resolve().parent
HANDLER_PATH = HOOK_DIR / "handler.py"


def _load_handler():
    spec = importlib.util.spec_from_file_location(
        "hermes_cursor_proxy_supervisor_runtime", HANDLER_PATH
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load Cursor supervisor handler: {HANDLER_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    handler = _load_handler()
    source_env = dict(os.environ)
    stop = threading.Event()

    def _stop(_signum, _frame) -> None:
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass

    try:
        handler.bootstrap_proxy_from_contract(source_env=source_env)
        if handler.adapter_autostart_requested(source_env):
            handler.ensure_adapter_running(
                source_env=source_env,
                host=source_env.get("HERMES_CURSOR_ADAPTER_HOST", handler.ADAPTER_DEFAULT_HOST),
                port=int(source_env.get("HERMES_CURSOR_ADAPTER_PORT", str(handler.ADAPTER_DEFAULT_PORT))),
            )
    except Exception:
        handler.terminate_owned_child()
        return 1

    try:
        while not stop.wait(1.0):
            pass
    finally:
        handler.terminate_owned_child()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
