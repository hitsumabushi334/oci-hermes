from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).parents[3]
PROMPT = (
    REPO_ROOT / "hermes-secretary-design" / "profiles" / "calendar" / "system-prompt.md"
)
CASES = REPO_ROOT / "hermes-secretary-design" / "testing" / "profile-behavior-cases.yml"


def test_calendar_prompt_routes_ambiguous_targets_through_bounded_listing() -> None:
    prompt = PROMPT.read_text(encoding="utf-8")

    assert "calendar_list_events" in prompt
    assert "calendar_get_event" in prompt
    assert "候補" in prompt
    assert "一意" in prompt
    assert "calendar_list_events" in prompt.split("曖昧", 1)[-1]


def test_calendar_prompt_documents_composite_mutations_and_retention() -> None:
    prompt = PROMPT.read_text(encoding="utf-8")

    for tool_name in (
        "calendar_create_event",
        "calendar_update_event",
        "calendar_delete_event",
    ):
        assert tool_name in prompt
    assert "operation_id" in prompt
    assert "終了日時" in prompt
    assert "2日" in prompt
    assert "RECONCILIATION_REQUIRED" in prompt
    assert "SQL" in prompt


def test_calendar_behavior_cases_cover_list_first_and_retention_boundaries() -> None:
    suite = yaml.safe_load(CASES.read_text(encoding="utf-8"))
    cases = {
        case["id"]: case for case in suite["cases"] if case["profile_id"] == "calendar"
    }

    expected_ids = {
        "calendar-list-first-for-ambiguous-target",
        "calendar-list-disambiguates-duplicate-names",
        "calendar-composite-create-owns-reference",
        "calendar-list-excludes-expired-reference",
        "calendar-recurring-parent-is-retained",
    }
    assert expected_ids <= cases.keys()

    ambiguous = cases["calendar-list-first-for-ambiguous-target"]["expected"]
    assert ambiguous["status"] == "needs_clarification"
    assert ambiguous["allowed_tools"] == ["calendar_list_events", "calendar_get_event"]
    assert "calendar_create_event" in ambiguous["must_not_use"]

    composite = cases["calendar-composite-create-owns-reference"]["expected"]
    assert composite["allowed_tools"] == ["calendar_create_event"]
    assert "direct_reference_write" in composite["must_not_use"]
