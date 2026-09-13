from pathlib import Path


ROOT = Path(__file__).parents[1]
SYSTEMD = ROOT / "deployment" / "systemd"


def test_all_primary_units_apply_baseline_hardening() -> None:
    units = sorted(SYSTEMD.glob("*.service"))
    assert {unit.name for unit in units} == {
        "hermes-gateway.service",
        "hermes-profile-manager.service",
        "hermes-shared-reference.service",
        "opencodex.service",
    }
    required = {
        "NoNewPrivileges=true",
        "PrivateTmp=true",
        "ProtectSystem=strict",
        "ProtectHome=true",
        "RestrictSUIDSGID=true",
        "LockPersonality=true",
        "MemoryMax=",
    }
    for unit in units:
        text = unit.read_text(encoding="utf-8")
        assert not required.difference(marker for marker in required if marker in text)
        assert "0.0.0.0" not in text


def test_gateway_has_no_cursor_service_dependency() -> None:
    gateway = (SYSTEMD / "hermes-gateway.service").read_text(encoding="utf-8")

    assert "hermes-cursor-adapter" not in gateway
    assert "cursor-api-proxy" not in gateway
    assert "Cursor provider plugin autostarts its loopback direct bridge" in gateway


def test_runbook_uses_plugin_autostart_and_fail_closed_aliases() -> None:
    runbook = (ROOT / "deployment" / "runbook.md").read_text(encoding="utf-8")

    assert "HERMES_CURSOR_DIRECT_AUTOSTART" in runbook
    assert "hermes-cursor-direct" in runbook
    assert "fails closed" in runbook.lower()
    assert "Cursor AgentService requests execution" in runbook
    assert "Cursor CLI" not in runbook
    assert "cursor-api-proxy" not in runbook
    assert "opencodex-gateway" not in runbook
    assert "Message Content Intent" in runbook
    assert "when profiles resolve" in runbook.lower()
    assert "message_specialist" in runbook
    assert "worker" in runbook
    assert "invoke_profile" not in runbook


def test_opencodex_unit_is_part_of_primary_systemd_set() -> None:
    opencodex = (SYSTEMD / "opencodex.service").read_text(encoding="utf-8")
    assert "opencodex-gateway" not in opencodex


def test_install_script_deploys_secretary_bridge_not_legacy_invoke() -> None:
    text = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    assert "secretary_bridge" in text
    copy_lines = [
        line.strip()
        for line in text.splitlines()
        if "secretary_invoke" in line and not line.strip().startswith("rm -rf")
    ]
    assert copy_lines == []


def test_oci_units_put_package_root_on_pythonpath() -> None:
    """`from runtime.caller` needs PREFIX, not only PREFIX/runtime, on PYTHONPATH."""
    expected = (
        "PYTHONPATH=/opt/hermes-secretary:/opt/hermes-secretary/runtime:"
        "/opt/hermes-secretary/lib"
    )
    for name in (
        "hermes-secretary-minimal.service",
        "hermes-secretary-calendar-retention.service",
    ):
        text = (ROOT / "deployment" / "oci" / name).read_text(encoding="utf-8")
        assert expected in text


def test_install_script_deploys_canonical_policy_directory() -> None:
    text = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    assert 'cp -a "${DESIGN_ROOT}/policy/." "${PREFIX}/policy/"' in text
    assert '"${PREFIX}/policy"' in text
