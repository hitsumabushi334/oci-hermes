from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]


def test_runtime_dependency_set_is_exactly_pinned() -> None:
    """Break caught: a mutable upstream version enters the direct runtime."""
    lock = yaml.safe_load(
        (ROOT / "versions.lock.yml").read_text(encoding="utf-8")
    )

    assert lock["hermes"] == {
        "version": "0.19.0",
        "release": "2026.7.20",
        "commit": "3ef6bbd201263d354fd83ec55b3c306ded2eb72a",
        "source": "https://github.com/NousResearch/hermes-agent",
        "update_gate": "canary_contract_suite",
    }
    assert lock["cursor_direct_provider"] == {
        "version": "2.0.0",
        "omp_commit": "667111575ebba136dadfd6989379e7f67e0d40d9",
        "agent_proto_blob": "766ee0c9419776c0c2f4d3d1cca53cc198a69840",
        "artifact_path": "cursor/provider-plugin/cursor",
        "update_gate": "canary_contract_suite",
    }
    assert lock["opencodex"]["version"] == "2.9.1"
    assert lock["opencodex"]["package"] == "@bitkyc08/opencodex"
    assert lock["opencodex"]["binary"] == "ocx"
    assert "cursor_api_proxy" not in lock
    assert "cursor_agent_cli" not in lock
    assert "cursor_adapter" not in lock
