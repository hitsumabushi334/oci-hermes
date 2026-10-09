from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]
PROFILE_IDS = {
    "general",
    "worker",
    "bot_admin",
    "pi",
    "calendar",
    "mail",
    "researcher",
    "discussion",
    "discussion_moa",
    "analysis",
    "librarian",
    "briefing",
    "ops",
    "reviewer",
}
MOA_PROFILE = "discussion_moa"
EMPTY_TEMPORAL_PROFILES = {"discussion_moa"}
TEMPORAL_PROFILE_IDS = PROFILE_IDS - EMPTY_TEMPORAL_PROFILES
TIME_TOOL = "secretary_current_datetime"


def test_profiles_declare_temporal_tool_policy() -> None:
    profiles = yaml.safe_load(
        (ROOT / "config" / "profiles.yml").read_text(encoding="utf-8")
    )["profiles"]

    assert set(profiles) == PROFILE_IDS
    for profile_id in TEMPORAL_PROFILE_IDS:
        assert profiles[profile_id]["temporal_tools"] == [TIME_TOOL]
    for profile_id in EMPTY_TEMPORAL_PROFILES:
        assert profiles[profile_id]["temporal_tools"] == []


def test_temporal_tool_policy_matches_toolsets() -> None:
    toolsets = yaml.safe_load(
        (ROOT / "config" / "toolsets.yml").read_text(encoding="utf-8")
    )
    policies = toolsets["profile_toolsets"]

    assert TIME_TOOL in toolsets["toolset_catalog"]
    for profile_id in TEMPORAL_PROFILE_IDS:
        assert TIME_TOOL in policies[profile_id]["allow"]
    assert TIME_TOOL not in policies[MOA_PROFILE]["allow"]
    assert TIME_TOOL in policies[MOA_PROFILE]["disabled_tools"]


def test_temporal_profiles_require_tool_based_anchoring() -> None:
    required_phrases = (
        TIME_TOOL,
        "現在日時",
        "曜日",
        "Asia/Tokyo",
        "推測しない",
    )

    for profile_id in TEMPORAL_PROFILE_IDS:
        prompt = (
            ROOT / "profiles" / profile_id / "system-prompt.md"
        ).read_text(encoding="utf-8")
        missing = [phrase for phrase in required_phrases if phrase not in prompt]
        assert not missing, f"{profile_id} missing temporal contract: {missing}"


def test_moa_has_no_datetime_tool_or_temporal_lookup_contract() -> None:
    prompt = (
        ROOT / "profiles" / MOA_PROFILE / "system-prompt.md"
    ).read_text(encoding="utf-8")

    assert TIME_TOOL not in prompt
    assert "日時・曜日を取得するToolは提供しない" in prompt


def test_temporal_contract_is_documented_for_shared_prompt_layers() -> None:
    contract = (
        ROOT / "profiles" / "common" / "temporal-contract.md"
    ).read_text(encoding="utf-8")

    assert TIME_TOOL in contract
    assert "RFC3339" in contract
    assert "曜日" in contract
    assert "推測しない" in contract
    assert "discussion_moa" in contract