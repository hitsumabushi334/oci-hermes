import json
from pathlib import Path

ROOT = Path(__file__).parents[1]
RUNTIME = ROOT / "cursor" / "provider-plugin" / "cursor" / "runtime"


def test_cursor_direct_runtime_pins_build_dependencies() -> None:
    """Break caught: a mutable Node or code-generation dependency enters the bundle."""
    package = json.loads((RUNTIME / "package.json").read_text(encoding="utf-8"))

    assert package["engines"]["node"] == ">=20.11"
    assert package["dependencies"] == {"@bufbuild/protobuf": "2.12.1"}
    assert package["devDependencies"] == {
        "@bufbuild/buf": "1.72.0",
        "@bufbuild/protoc-gen-es": "2.12.1",
        "esbuild": "0.28.1",
    }
    assert package["scripts"]["test"] == "node --test"


def test_cursor_protocol_and_install_bundle_are_checked_in() -> None:
    """Break caught: an installed plugin needs npm or an unpinned protocol download."""
    assert (RUNTIME / "proto" / "agent.proto").is_file()
    assert (RUNTIME / "gen" / "agent_pb.js").is_file()
    assert (RUNTIME / "dist" / "cursor-direct-bridge.mjs").is_file()

    notice = (
        ROOT
        / "cursor"
        / "provider-plugin"
        / "cursor"
        / "THIRD_PARTY_NOTICES.md"
    )
    assert (
        "667111575ebba136dadfd6989379e7f67e0d40d9"
        in notice.read_text(encoding="utf-8")
    )


def test_cursor_direct_runtime_never_executes_model_requested_tools() -> None:
    """Break caught: the bridge imports a filesystem or subprocess executor."""
    source_directory = RUNTIME / "src"
    tool_bridge = source_directory / "tool-bridge.mjs"
    assert tool_bridge.is_file()

    for source in source_directory.glob("*.mjs"):
        text = source.read_text(encoding="utf-8")
        assert "node:child_process" not in text, source
        if source.name != "auth.mjs":
            assert 'from "node:fs' not in text, source
            assert "from 'node:fs" not in text, source


def test_no_cursor_cli_proxy_or_adapter_runtime_remains() -> None:
    forbidden = [
        ROOT / "cursor" / "adapter.py",
        ROOT / "cursor" / "adapter-protocol.md",
        ROOT / "cursor" / "protocol-fixtures.json",
        ROOT / "cursor" / "proxy-patch.md",
        ROOT / "cursor" / "provider_availability.py",
        ROOT / "cursor" / "runtime_guard.py",
        ROOT / "cursor" / "timeout_contract.py",
        ROOT / "cursor" / "hooks" / "cursor-proxy-supervisor",
        ROOT / "scripts" / "hermes_cursor_adapter.py",
        ROOT / "deployment" / "systemd" / "cursor-api-proxy.service",
        ROOT / "deployment" / "systemd" / "hermes-cursor-adapter.service",
        ROOT / "api" / "cursor-adapter.openapi.yaml",
    ]
    assert not [str(path) for path in forbidden if path.exists()]


def test_direct_environment_and_openapi_replace_adapter_contracts() -> None:
    assert (ROOT / "cursor" / "cursor-direct.env.example").is_file()
    assert (ROOT / "api" / "cursor-direct-provider.openapi.yaml").is_file()
    assert not (ROOT / "cursor" / "cursor-adapter.env.example").exists()



def test_live_install_and_noninteractive_acceptance_are_reproducible() -> None:
    installer = (ROOT / "scripts" / "install_cursor_direct.ps1").read_text(
        encoding="utf-8"
    )
    acceptance = (ROOT / "scripts" / "cursor_direct_acceptance.py").read_text(
        encoding="utf-8"
    )

    assert "cursor-plugin-old" in installer
    assert "HERMES_CURSOR_DIRECT_AUTOSTART=true" in installer
    assert "CURSOR_API_KEY_FILE=" in installer
    assert "Get-NetTCPConnection" in installer
    assert "cursor-direct-bridge.mjs" in installer
    assert "Stop-Process" in installer
    assert "Refusing to stop a foreign listener" in installer
    assert "[Threading.Mutex]" in installer
    assert "cursor-direct-$timestamp-$([guid]::NewGuid().ToString('N'))" in installer
    assert '"chat",' in acceptance
    assert '"-q",' in acceptance
    assert '"--cli",' in acceptance
    assert "cursor-model-composer-2-5@1" in acceptance
    assert "tool_result_received" in acceptance
    assert "content_chunk" in acceptance
