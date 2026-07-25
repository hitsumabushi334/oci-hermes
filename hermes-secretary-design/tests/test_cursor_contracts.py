import json
from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_cursor_provider_plugin_is_valid_python() -> None:
    """Break caught: the drop-in Hermes provider cannot be discovered due to syntax errors."""
    plugin = ROOT / "cursor" / "provider-plugin" / "cursor" / "__init__.py"
    compile(plugin.read_text(encoding="utf-8"), str(plugin), "exec")


def test_cursor_protocol_has_positive_and_fail_closed_vectors() -> None:
    """Break caught: adapter behavior is underspecified for a protocol branch."""
    fixture_path = ROOT / "cursor" / "protocol-fixtures.json"
    fixtures = json.loads(fixture_path.read_text(encoding="utf-8"))
    fixture_ids = {fixture["id"] for fixture in fixtures}

    assert {
        "auto-text",
        "auto-valid-tool",
        "none-rejects-tool",
        "required-rejects-text",
        "named-rejects-other-tool",
        "rejects-wrong-nonce",
        "rejects-unknown-tool",
        "rejects-invalid-arguments",
        "rejects-envelope-prose",
        "preserves-sensitive-brand-terms",
    } <= fixture_ids

    for fixture in fixtures:
        assert fixture["expected"]["kind"] in {"text", "tool_call", "error"}
        if fixture["expected"]["kind"] == "error":
            assert fixture["expected"]["code"] == "TOOL_PROTOCOL_VIOLATION"


def test_cursor_runtime_example_disables_cursor_side_effects() -> None:
    """Break caught: Cursor CLI regains workspace, MCP, or force capabilities."""
    env_text = (ROOT / "cursor" / "cursor-adapter.env.example").read_text(
        encoding="utf-8"
    )

    assert "CURSOR_BRIDGE_CHAT_ONLY_WORKSPACE=true" in env_text
    assert "CURSOR_BRIDGE_MODE=ask" in env_text
    assert "CURSOR_BRIDGE_FORCE=false" in env_text
    assert "CURSOR_BRIDGE_APPROVE_MCPS=false" in env_text
    assert "CURSOR_BRIDGE_SANITIZE_POLICY=telemetry-only" in env_text
    assert "CURSOR_BRIDGE_LOG_CONTENT=false" in env_text
