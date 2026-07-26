from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_cursor_provider_plugin_is_valid_python() -> None:
    plugin = ROOT / "cursor" / "provider-plugin" / "cursor" / "__init__.py"
    compile(plugin.read_text(encoding="utf-8"), str(plugin), "exec")


def test_cursor_direct_environment_is_path_only() -> None:
    env_text = (ROOT / "cursor" / "cursor-direct.env.example").read_text(
        encoding="utf-8"
    )
    assignments = {
        line.split("=", 1)[0]
        for line in env_text.splitlines()
        if line and not line.startswith("#") and "=" in line
    }
    assert assignments == {
        "HERMES_CURSOR_DIRECT_AUTOSTART",
        "HERMES_CURSOR_DIRECT_NODE",
        "HERMES_CURSOR_DIRECT_HOST",
        "HERMES_CURSOR_DIRECT_PORT",
        "HERMES_CURSOR_DIRECT_KEY_FILE",
        "CURSOR_ACCESS_TOKEN_FILE",
        "CURSOR_REFRESH_TOKEN_FILE",
        "HERMES_CURSOR_DIRECT_DIAGNOSTICS_FILE",
    }
    assert "CURSOR_ACCESS_TOKEN=" not in env_text
    assert "CURSOR_REFRESH_TOKEN=" not in env_text
    assert "CURSOR_API_KEY=" not in env_text


def test_cursor_direct_runtime_never_imports_an_executor() -> None:
    source = ROOT / "cursor" / "provider-plugin" / "cursor" / "runtime" / "src"
    for path in source.glob("*.mjs"):
        text = path.read_text(encoding="utf-8")
        assert "node:child_process" not in text
        assert "cursor-agent" not in text.lower()
