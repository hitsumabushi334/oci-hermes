"""Live E2E runner for ``tests/test_live_e2e_gate.py`` (``HERMES_E2E=1``).

Run on the OCI host only, never on a developer machine with a live gateway:

    HERMES_E2E=1 HERMES_E2E_REPORT=/var/lib/hermes-secretary/e2e.jsonl \
    HERMES_E2E_SECRETS_FILE=/etc/hermes-secrets/e2e.env \
    uv run pytest -m live tests/test_live_e2e_gate.py

* Each case is ``live`` (automated against the real Hermes CLI) or ``manual``
  (checklist in ``testing/acceptance.md``). Manual cases are reported as
  ``skipped``, never as passed.
* Cases with side effects (restart, Discord posts, Calendar/Mail writes) run
  only with ``HERMES_E2E_ALLOW_SIDE_EFFECTS=1``.
* Secrets are read from a 0600 ``KEY=VALUE`` file into the child environment
  only; they never appear in argv, the report, or this process' environment.
* The JSONL report records case, mode, status and a fixed detail string; CLI
  output is not copied into it.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from runtime.config import list_profile_ids

HERMES_BIN = os.environ.get("HERMES_BIN", "hermes")
GATEWAY_STATUS_ARGV = [HERMES_BIN, "gateway", "status"]
# The gateway runs under this unit, not a Hermes-managed one; `hermes gateway
# restart` could start a second Discord-connected gateway (needs root).
GATEWAY_RESTART_ARGV = ["systemctl", "restart", "hermes-secretary-minimal.service"]
PROFILE_LIST_ARGV = [HERMES_BIN, "profile", "list"]
CRON_LIST_ARGV = [HERMES_BIN, "cron", "list"]

Cli = Callable[[list[str], dict[str, str]], tuple[int, str]]


@dataclass(frozen=True)
class CaseSpec:
    mode: str  # "live" | "manual"
    side_effects: bool = False
    check: Callable[[Cli, dict[str, str]], tuple[bool, str]] | None = None


def _gateway_running(cli: Cli, env: dict[str, str]) -> tuple[bool, str]:
    code, out = cli(list(GATEWAY_STATUS_ARGV), env)
    running = code == 0 and "running" in out.lower() and "not running" not in out.lower()
    return running, "gateway running" if running else "gateway not running"


def _profiles_listed(cli: Cli, env: dict[str, str]) -> tuple[bool, str]:
    expected = sorted(list_profile_ids())
    code, out = cli(list(PROFILE_LIST_ARGV), env)
    listed = set(re.findall(r"[A-Za-z0-9_-]+", out))
    missing = [name for name in expected if name not in listed]
    ok = code == 0 and bool(expected) and not missing
    return ok, "all canonical profiles listed" if ok else f"missing profiles: {missing}"


def _cron_listed(cli: Cli, env: dict[str, str]) -> tuple[bool, str]:
    code, _ = cli(list(CRON_LIST_ARGV), env)
    return code == 0, "cron list ok" if code == 0 else "cron list failed"


def _restart_recovers(cli: Cli, env: dict[str, str]) -> tuple[bool, str]:
    code, _ = cli(list(GATEWAY_RESTART_ARGV), env)
    if code != 0:
        return False, "gateway restart failed"
    for _ in range(30):
        ok, _detail = _gateway_running(cli, env)
        if ok:
            return True, "gateway running after restart"
        time.sleep(2)
    return False, "gateway not running after restart"


_MANUAL = CaseSpec(mode="manual")
_MANUAL_SIDE_EFFECT = CaseSpec(mode="manual", side_effects=True)

CASES: dict[str, CaseSpec] = {
    "Bot/Profile isolation": CaseSpec(mode="live", check=_profiles_listed),
    "Calendar continuity": _MANUAL_SIDE_EFFECT,
    "Discord specialist dispatch": _MANUAL_SIDE_EFFECT,
    "Kanban workflow": _MANUAL_SIDE_EFFECT,
    "Cron continuity": CaseSpec(mode="live", check=_cron_listed),
    "state.db concurrency": _MANUAL,
    "Profile isolation": CaseSpec(mode="live", check=_profiles_listed),
    "Calendar recent reference": _MANUAL,
    "Mail continuity": _MANUAL_SIDE_EFFECT,
    "Mail recent reference": _MANUAL,
    "Cross-profile session search": _MANUAL,
    "Research browser": _MANUAL,
    "Attachment handling": _MANUAL,
    "Artifact handling": _MANUAL,
    "Shared Reference": _MANUAL,
    "Librarian": _MANUAL_SIDE_EFFECT,
    "Ops": CaseSpec(mode="live", check=_gateway_running),
    "Worker/Kanban": _MANUAL_SIDE_EFFECT,
    "Cron/Briefing": CaseSpec(mode="live", check=_cron_listed),
    "Bot Admin create Bot": _MANUAL_SIDE_EFFECT,
    "Bot Admin create Discord channel": _MANUAL_SIDE_EFFECT,
    "Pi Tool Request": _MANUAL_SIDE_EFFECT,
    "Pi Tool build": _MANUAL_SIDE_EFFECT,
    "Tool install validation": _MANUAL_SIDE_EFFECT,
    "restart recovery": CaseSpec(mode="live", side_effects=True, check=_restart_recovers),
}


def _load_secrets() -> dict[str, str]:
    path_value = os.environ.get("HERMES_E2E_SECRETS_FILE", "").strip()
    if not path_value:
        return {}
    path = Path(path_value)
    if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise PermissionError("HERMES_E2E_SECRETS_FILE must not be group/world accessible")
    secrets: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        secrets[key.strip()] = value.strip()
    return secrets


def _subprocess_cli(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
    completed = subprocess.run(
        argv, capture_output=True, text=True, timeout=120, env=env, check=False
    )
    return completed.returncode, completed.stdout


def _report(record: dict[str, Any]) -> None:
    target = os.environ.get("HERMES_E2E_REPORT", "").strip()
    if not target:
        return
    line = {**record, "at": datetime.now(UTC).isoformat(timespec="seconds")}
    with Path(target).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(line, ensure_ascii=False) + "\n")


def run_case(case_name: str, *, cli: Cli | None = None) -> dict[str, Any]:
    """Run one acceptance case and return ``{case, mode, status, detail}``."""
    spec = CASES.get(case_name)
    if spec is None:
        raise KeyError(f"unknown live case: {case_name}")
    allow_side_effects = os.environ.get("HERMES_E2E_ALLOW_SIDE_EFFECTS", "").strip() == "1"
    if spec.mode != "live" or spec.check is None:
        result = {"case": case_name, "mode": "skipped", "status": "skipped",
                  "detail": "manual verification (testing/acceptance.md)"}
    elif spec.side_effects and not allow_side_effects:
        result = {"case": case_name, "mode": "skipped", "status": "skipped",
                  "detail": "side effects require HERMES_E2E_ALLOW_SIDE_EFFECTS=1"}
    else:
        env = {**os.environ, **_load_secrets()}
        ok, detail = spec.check(cli or _subprocess_cli, env)
        result = {"case": case_name, "mode": "live", "status": "pass" if ok else "fail",
                  "detail": detail}
    _report(result)
    return result


if __name__ == "__main__":
    summary = [run_case(name) for name in CASES]
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    sys.exit(1 if any(item["status"] == "fail" for item in summary) else 0)
