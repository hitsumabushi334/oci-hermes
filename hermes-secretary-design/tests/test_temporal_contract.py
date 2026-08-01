from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
PROFILE_IDS = {
    "general",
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
TIME_TOOL = "secretary_current_datetime"


def test_every_profile_exposes_the_shared_datetime_tool() -> None:
    toolsets = yaml.safe_load(
        (ROOT / "config" / "toolsets.yml").read_text(encoding="utf-8")
    )

    assert TIME_TOOL in toolsets["toolset_catalog"]
    assert all(
        TIME_TOOL in toolsets["profile_toolsets"][profile_id]["allow"]
        for profile_id in PROFILE_IDS
    )


def test_every_profile_prompt_requires_tool_based_temporal_anchoring() -> None:
    required_phrases = (
        "secretary_current_datetime",
        "現在日時",
        "曜日",
        "Asia/Tokyo",
        "推測しない",
    )

    for profile_id in PROFILE_IDS:
        prompt = (
            ROOT / "profiles" / profile_id / "system-prompt.md"
        ).read_text(encoding="utf-8")
        missing = [phrase for phrase in required_phrases if phrase not in prompt]
        assert not missing, f"{profile_id} missing temporal contract: {missing}"


def test_temporal_contract_is_documented_for_shared_prompt_layers() -> None:
    contract = (
        ROOT / "profiles" / "common" / "temporal-contract.md"
    ).read_text(encoding="utf-8")

    assert TIME_TOOL in contract
    assert "RFC3339" in contract
    assert "曜日" in contract
    assert "推測しない" in contract
