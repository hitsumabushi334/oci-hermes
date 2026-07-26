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
