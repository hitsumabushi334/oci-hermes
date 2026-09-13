from __future__ import annotations

import os

import pytest

LIVE_CASES = (
    "Bot/Profile isolation",
    "Calendar continuity",
    "Discord specialist dispatch",
    "Kanban workflow",
    "Cron continuity",
    "state.db concurrency",
)


@pytest.mark.parametrize("case_name", LIVE_CASES)
def test_live_acceptance_requires_hermes_e2e(case_name: str) -> None:
    """Live Gateway cases are never unit PASS. Skip until a staging runner exists."""
    _ = os.environ.get("HERMES_E2E")
    pytest.skip(f"SKIP (live gateway required): {case_name}")
