from pathlib import Path
import re


ROOT = Path(__file__).parents[1]


def test_all_sixteen_extensions_are_uniquely_designed() -> None:
    """Break caught: an extension is omitted or receives an untracked identifier."""
    text = (ROOT / "extensions" / "extensions.md").read_text(encoding="utf-8")
    actual = set(re.findall(r"\bEXT-\d{2}\b", text))
    expected = {f"EXT-{index:02d}" for index in range(1, 17)}

    assert actual == expected
    for extension_id in expected:
        assert text.count(f"| {extension_id} |") == 1


def test_deprecated_architectures_remain_explicit_non_goals() -> None:
    """Break caught: a v2.1 replacement path silently returns to the design."""
    text = (ROOT / "architecture" / "architecture.md").read_text(encoding="utf-8")
    non_goals = text.split("## 明示的な非採用", maxsplit=1)[1].split(
        "## バージョン境界", maxsplit=1
    )[0]

    for marker in (
        "LLMを使うAgent Router",
        "Profile別API Server Port",
        "Callerが指定するURL",
        "Hermes SSEを置換する独自Progress Store",
        "独自MoA fan-out",
    ):
        assert marker in non_goals
