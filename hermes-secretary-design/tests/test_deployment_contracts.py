from pathlib import Path


ROOT = Path(__file__).parents[1]
SYSTEMD = ROOT / "deployment" / "systemd"


def test_all_primary_units_apply_baseline_hardening() -> None:
    """Break caught: a service ships without the minimum systemd sandbox."""
    units = sorted(SYSTEMD.glob("*.service"))
    assert len(units) == 5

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
        assert not required.difference(
            marker for marker in required if marker in text
        ), unit.name
        assert "0.0.0.0" not in text


def test_gateway_wants_adapter_at_startup_without_hard_dependency() -> None:
    gateway = (SYSTEMD / "hermes-gateway.service").read_text(encoding="utf-8")

    assert "After=network-online.target hermes-profile-manager.service hermes-shared-reference.service hermes-cursor-adapter.service" in gateway
    assert "Wants=network-online.target hermes-cursor-adapter.service" in gateway
    assert "Requires=hermes-cursor-adapter.service" not in gateway


def test_cursor_proxy_launch_modes_are_exclusive() -> None:
    """Break caught: the adapter starts a second proxy path beside the gateway hook."""
    adapter = (SYSTEMD / "hermes-cursor-adapter.service").read_text(encoding="utf-8")
    proxy = (SYSTEMD / "cursor-api-proxy.service").read_text(encoding="utf-8")
    runbook = (ROOT / "deployment" / "runbook.md").read_text(encoding="utf-8")

    assert "\nRequires=cursor-api-proxy.service" not in adapter
    assert "\nAfter=network.target cursor-api-proxy.service" not in adapter
    assert "alternate-only" in proxy
    assert "cursor-proxy-supervisor" in proxy
    assert "ExecStart=/usr/bin/python3 /opt/hermes-secretary/scripts/hermes_cursor_adapter.py" in adapter
    assert "ReadOnlyPaths=/etc/hermes-secretary /etc/hermes-secrets" in adapter
    assert "Do not enable" in runbook
    assert "cursor-proxy-supervisor" in runbook


def test_x86_fallback_decouples_local_proxy_and_limits_concurrency() -> None:
    """Break caught: the A1 adapter still requires a local proxy in split mode."""
    override = (
        SYSTEMD
        / "x86-fallback"
        / "hermes-cursor-adapter.service.d"
        / "override.conf"
    ).read_text(encoding="utf-8")
    env = (
        SYSTEMD / "x86-fallback" / "cursor-adapter-x86.env.example"
    ).read_text(encoding="utf-8")

    assert "Requires=" in override
    assert "After=network-online.target" in override
    assert "HERMES_CURSOR_PROXY_BASE_URL=http://127.0.0.1:8766/v1" in env
    assert "HERMES_CURSOR_MAX_CONCURRENCY=1" in env


def test_x86_acceptance_gate_is_explicit() -> None:
    """Break caught: low-memory fallback gets promoted without soak criteria."""
    runbook = (ROOT / "deployment" / "runbook.md").read_text(encoding="utf-8")

    assert "20通常会話＋20 Tool往復" in runbook
    assert "Peak RSS 850MiB未満" in runbook
    assert "OOM/Service restart 0" in runbook


def test_alias_fail_closed_documented_in_runbook_and_units() -> None:
    """Break caught: operators add Requires=cursor-api-proxy and block Gateway on proxy loss."""
    gateway = (SYSTEMD / "hermes-gateway.service").read_text(encoding="utf-8")
    adapter = (SYSTEMD / "hermes-cursor-adapter.service").read_text(encoding="utf-8")
    runbook = (ROOT / "deployment" / "runbook.md").read_text(encoding="utf-8")

    assert "\nRequires=cursor-api-proxy.service" not in gateway
    assert "\nRequires=cursor-api-proxy.service" not in adapter
    assert "Alias fail-closed" in runbook
    assert "fail-closed" in runbook.lower()
    assert "暗黙Provider切替なし" in runbook or "implicit fallback" in runbook.lower()
    assert "Alias fail-closed" in gateway or "fail-closed" in gateway.lower()
    assert "alternate-only" in adapter or "alternate-only" in (SYSTEMD / "cursor-api-proxy.service").read_text(encoding="utf-8")
