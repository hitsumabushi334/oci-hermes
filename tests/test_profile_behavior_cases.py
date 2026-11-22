from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]
EXPECTED_PROFILES = {
    "general",
    "worker",
    "calendar",
    "mail",
    "researcher",
    "discussion",
    "discussion_moa",
    "analysis",
    "librarian",
    "briefing",
    "ops",
}


def test_each_profile_has_positive_and_boundary_behavior_cases() -> None:
    """Break caught: a prompt ships without representative positive and negative evals."""
    suite_path = ROOT / "testing" / "profile-behavior-cases.yml"
    suite = yaml.safe_load(suite_path.read_text(encoding="utf-8"))
    cases = suite["cases"]
    counts = Counter(case["profile_id"] for case in cases)

    assert set(counts) == EXPECTED_PROFILES
    assert all(counts[profile_id] >= 2 for profile_id in EXPECTED_PROFILES)
    assert len({case["id"] for case in cases}) == len(cases)

    for profile_id in EXPECTED_PROFILES:
        profile_cases = [
            case for case in cases if case["profile_id"] == profile_id
        ]
        assert any(case["kind"] == "positive" for case in profile_cases)
        assert any(case["kind"] == "boundary" for case in profile_cases)


def test_moa_behavior_cases_never_authorize_external_tools() -> None:
    """Break caught: an MoA eval normalizes access to a business or retrieval tool."""
    suite = yaml.safe_load(
        (ROOT / "testing" / "profile-behavior-cases.yml").read_text(
            encoding="utf-8"
        )
    )
    moa_cases = [
        case for case in suite["cases"] if case["profile_id"] == "discussion_moa"
    ]

    for case in moa_cases:
        expected = case["expected"]
        assert set(expected.get("allowed_tools", [])) <= {"moa"}
        assert "message_specialist" in expected.get("must_not_use", [])
