import hashlib
from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]


def test_runtime_dependency_set_is_exactly_pinned() -> None:
    """Break caught: a mutable upstream version enters the production baseline."""
    lock = yaml.safe_load(
        (ROOT / "versions.lock.yml").read_text(encoding="utf-8")
    )

    assert lock["hermes"]["version"] == "0.19.0"
    assert (
        lock["hermes"]["commit"]
        == "3ef6bbd201263d354fd83ec55b3c306ded2eb72a"
    )
    assert lock["cursor_api_proxy"]["version"] == "1.2.0"
    assert (
        lock["cursor_api_proxy"]["commit"]
        == "74aa005bd89390c156a8681a96f6c9655521cbde"
    )
    runtime_archive = ROOT / lock["cursor_api_proxy"]["runtime_archive_path"]
    assert runtime_archive.is_file()
    runtime_sha512 = lock["cursor_api_proxy"]["runtime_archive_sha512"]
    assert len(runtime_sha512) == 128
    assert hashlib.sha512(runtime_archive.read_bytes()).hexdigest() == runtime_sha512
    assert (
        ROOT / lock["cursor_api_proxy"]["runtime_bundle_manifest"]
    ).is_file()
    assert lock["cursor_agent_cli"]["build"] == "2026.02.27-e7d2ef6"

    for component_id in (
        "hermes",
        "cursor_api_proxy",
        "cursor_agent_cli",
        "cursor_provider_plugin",
        "cursor_adapter",
    ):
        assert lock[component_id]["update_gate"] == "canary_contract_suite"
