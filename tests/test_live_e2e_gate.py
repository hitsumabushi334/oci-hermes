from __future__ import annotations

import importlib
import importlib.util
import os
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

import pytest

LIVE_CASES = (
    # Keep the original case names as stable acceptance identifiers.
    "Bot/Profile isolation",
    "Calendar continuity",
    "Discord specialist dispatch",
    "Kanban workflow",
    "Cron continuity",
    "state.db concurrency",
    # v3.1 acceptance cases.
    "Profile isolation",
    "Calendar recent reference",
    "Mail continuity",
    "Mail recent reference",
    "Cross-profile session search",
    "Research browser",
    "Attachment handling",
    "Artifact handling",
    "Shared Reference",
    "Librarian",
    "Ops",
    "Worker/Kanban",
    "Cron/Briefing",
    "Bot Admin create Bot",
    "Bot Admin create Discord channel",
    "Pi Tool Request",
    "Pi Tool build",
    "Tool install validation",
    "restart recovery",
)

_FALSE_VALUES = {"", "0", "false", "no", "off"}
_DEFAULT_RUNNER_MODULES = ("live_e2e_runner", "tests.live_e2e_runner")


def _load_runner() -> tuple[ModuleType | None, str | None]:
    """Load the configured live runner without making it a test dependency."""
    configured = os.environ.get("HERMES_E2E_RUNNER", "").strip()
    candidates = (configured,) if configured else _DEFAULT_RUNNER_MODULES

    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if path.suffix == ".py" and path.is_file():
            try:
                module_name = f"_hermes_live_runner_{abs(hash(path.resolve()))}"
                spec = importlib.util.spec_from_file_location(module_name, path)
                if spec is None or spec.loader is None:
                    continue
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            except Exception:
                continue
            return module, candidate
        try:
            return importlib.import_module(candidate), candidate
        except Exception:
            # A missing dependency or import error means this is not an
            # available runner; the test below reports a clear failure.
            continue
    return None, configured or None


def _run_case(module: ModuleType, case_name: str) -> Any:
    runner: Callable[[str], Any] | None = getattr(module, "run_case", None)
    if runner is None:
        runner = getattr(module, "run", None)
    if not callable(runner):
        pytest.fail(
            "HERMES_E2E=1 requires HERMES_E2E_RUNNER to expose "
            "run_case(case_name) or run(case_name)"
        )
    return runner(case_name)


@pytest.mark.live
@pytest.mark.parametrize("case_name", LIVE_CASES)
def test_live_acceptance_requires_hermes_e2e(case_name: str) -> None:
    """Live cases skip only when disabled and otherwise execute a real runner."""
    enabled = os.environ.get("HERMES_E2E", "").strip().lower()
    if enabled in _FALSE_VALUES:
        pytest.skip(f"SKIP (live gateway required): {case_name}")

    runner, runner_name = _load_runner()
    if runner is None:
        pytest.fail(
            f"HERMES_E2E is enabled for {case_name}, but no live runner is "
            "available; set HERMES_E2E_RUNNER to a runner module or .py path"
        )

    try:
        result = _run_case(runner, case_name)
    except pytest.fail.Exception:
        raise
    except Exception as exc:
        pytest.fail(f"live runner {runner_name or '<default>'} failed: {exc}")
    if isinstance(result, dict):
        # Structured result from tests/live_e2e_runner.py: a skipped case is
        # never reported as passed, so live and unverified stay distinguishable.
        if result.get("status") == "skipped":
            pytest.skip(f"SKIP ({result.get('detail', 'not automated')}): {case_name}")
        if result.get("status") != "pass":
            pytest.fail(f"live runner reported {result.get('status')} for {case_name}: {result.get('detail')}")
        return
    if result is False:
        pytest.fail(f"live runner {runner_name or '<default>'} reported failure for {case_name}")
