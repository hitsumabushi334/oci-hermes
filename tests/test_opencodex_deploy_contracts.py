from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SYSTEMD = ROOT / "deployment" / "systemd"
OCI = ROOT / "deployment" / "oci"
INSTALL_SH = OCI / "install.sh"
MINIMAL_UNIT = OCI / "hermes-secretary-minimal.service"
OPENCODEX_UNIT = SYSTEMD / "opencodex.service"
README = OCI / "README.md"
SMOKE = OCI / "smoke-test.sh"
RUNBOOK = ROOT / "deployment" / "runbook.md"
LOCK = ROOT / "versions.lock.yml"

OPENCODEX_HARDENING_MARKERS = {
    "NoNewPrivileges=true",
    "PrivateTmp=true",
    "ProtectSystem=strict",
    "ProtectHome=true",
    "RestrictSUIDSGID=true",
    "LockPersonality=true",
    "MemoryMax=",
}


def test_opencodex_service_uses_ocx_execstart() -> None:
    text = OPENCODEX_UNIT.read_text(encoding="utf-8")

    assert "/opt/opencodex/bin/ocx" in text
    assert "start --port 10100" in text
    assert "EnvironmentFile=-/etc/hermes-secretary/opencodex.env" in text
    assert "opencodex-gateway" not in text


def test_opencodex_service_retains_hardening() -> None:
    text = OPENCODEX_UNIT.read_text(encoding="utf-8")

    assert "0.0.0.0" not in text
    assert not OPENCODEX_HARDENING_MARKERS.difference(
        marker for marker in OPENCODEX_HARDENING_MARKERS if marker in text
    )


def test_hermes_secretary_minimal_wants_after_opencodex_not_requires() -> None:
    text = MINIMAL_UNIT.read_text(encoding="utf-8")

    assert "Requires=opencodex" not in text
    assert "Requires=opencodex.service" not in text
    assert "After=opencodex.service" in text or "After=opencodex" in text
    assert "Wants=opencodex.service" in text or "Wants=opencodex" in text


def test_install_sh_pins_opencodex_package_and_enables_service() -> None:
    text = INSTALL_SH.read_text(encoding="utf-8")

    assert 'OPENCODEX_VERSION="$(read_lock_value opencodex version)"' in text
    assert 'OPENCODEX_PACKAGE="$(read_lock_value opencodex package)"' in text
    assert 'npm install -g --prefix "${OPENCODEX_PREFIX}" "${OPENCODEX_PACKAGE}@${OPENCODEX_VERSION}"' in text
    assert "systemctl enable opencodex.service" in text or "systemctl enable opencodex" in text
    assert "opencodex-gateway" not in text


def test_readme_documents_provider_conditional_credentials() -> None:
    text = README.read_text(encoding="utf-8")

    assert "Cursor Direct は必須" not in text
    assert "opencodex-gateway" not in text
    assert "Message Content Intent" in text
    assert "free_response_channels" in text or "mention-free" in text.lower()
    assert "ocx init" in text or "ocx login" in text
    assert "/v1/responses" in text


def test_runbook_documents_opencodex_install_and_discord_intent() -> None:
    text = RUNBOOK.read_text(encoding="utf-8")

    assert "Message Content Intent" in text
    assert "@bitkyc08/opencodex" in text
    assert "OPENCODEX_HOME" in text
    assert "ocx init" in text or "ocx login" in text
    assert "/healthz" in text
    assert "/v1/responses" in text
    assert "installed" in text.lower() and "authenticated" in text.lower()
    assert "opencodex-gateway" not in text


def test_smoke_test_checks_opencodex_responses_canary() -> None:
    text = SMOKE.read_text(encoding="utf-8")

    assert "/v1/responses" in text
    assert "/v1/chat/completions" in text
    hermes_probe = text.split("/v1/chat/completions", 1)[1].split('hermes_e2e_status="000"', 1)[0]
    assert r'\"provider\":\"opencodex\"' in hermes_probe
    assert "${hermes_e2e_body##*.}" in hermes_probe
    assert "Hermes → OpenCodex E2E" in text
    assert "NOT PASS" in text or "not pass" in text.lower()
    assert "max_output_tokens" in text


def test_versions_lock_opencodex_pin_fields() -> None:
    lock = yaml.safe_load(LOCK.read_text(encoding="utf-8"))

    assert lock["opencodex"]["version"] == "2.100.29"
    assert lock["opencodex"]["package"] == "@bitkyc08/opencodex"
    assert lock["opencodex"]["binary"] == "ocx"
