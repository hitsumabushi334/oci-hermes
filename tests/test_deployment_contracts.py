import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]
SYSTEMD = ROOT / "deployment" / "systemd"
OCI_UNIT = ROOT / "deployment" / "oci" / "hermes-secretary-minimal.service"

HERMES_COMPATIBILITY = {
    "hermes_version": "1.0.0",
    "hermes_release": "2026.9.24",
    "hermes_commit": "2e0157dd930767521e3f9ed1a7f61a7b59a0576d",
}


def test_oci_installer_renders_service_user_writable_home_without_root() -> None:
    install = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    renders = [line.strip() for line in install.splitlines() if "-m runtime.config --output" in line]
    assert renders == [
        'runuser -u hermes -- "${PYTHON_BIN}" -m runtime.config --output "${HERMES_HOME}"'
    ]
    assert install.index('chown -R hermes:hermes "${HERMES_HOME}"') < install.index(renders[0])
    smoke = (ROOT / "deployment" / "oci" / "smoke-test.sh").read_text(encoding="utf-8")
    assert [line.strip() for line in smoke.splitlines() if "-m runtime.config --output" in line] == renders


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not expose POSIX executable bits")
def test_oci_installer_is_executable() -> None:
    assert (ROOT / "deployment" / "oci" / "install.sh").stat().st_mode & 0o111


def test_oci_installer_installs_requirements_before_yaml_import() -> None:
    install = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    assert install.index('-r "${REPO_ROOT}/runtime/requirements.txt"') < install.index("import yaml")


@pytest.mark.skipif(sys.platform == "win32", reason="OCI installer requires POSIX Bash")
def test_oci_installer_defers_all_unit_activation_when_requested() -> None:
    install = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    activation = install[install.index("systemctl daemon-reload") : install.index('echo "Installed Hermes')]
    result = subprocess.run(
        ["bash", "-ec", 'systemctl() { echo "$*"; }; START_SERVICE=0; OPENCODEX_USED=1;\n' + activation],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.splitlines() == ["daemon-reload"]


@pytest.mark.skipif(sys.platform == "win32", reason="OCI installer requires POSIX Bash and file modes")
def test_oci_installer_persists_the_gateway_python_environment(tmp_path: Path) -> None:
    install = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    setup = install[install.index('\nHERMES_HOME=') : install.index('\nHERMES_BIN=')]
    persist = install[install.index('\npersist_env_value()') : install.index('\nif ! command -v gh')]
    env_file = tmp_path / "gateway.env"
    env_file.write_text("# operator settings\nDISCORD_BOT_TOKEN=test-fixture\n", encoding="utf-8")
    shell = f"""
chown() {{ :; }}
unset HERMES_INSTALL_STATE_DIR
PYTHON_BIN={shlex.quote(sys.executable)}
ENV_FILE={shlex.quote(str(env_file))}
HERMES_HOME=/var/lib/custom-hermes
PI_REPO_ROOT=/pi
PI_WORKTREE_ROOT=/worktrees
ARTIFACT_ROOT=/artifacts
OBSIDIAN_VAULT=/vault
{setup}
{persist}
export -p | grep 'HERMES_INSTALL_STATE_DIR='
"""
    result = subprocess.run(["bash", "-ec", shell], check=True, capture_output=True, text=True)
    assert "HERMES_INSTALL_STATE_DIR=" in result.stdout
    expected = "HERMES_INSTALL_STATE_DIR=/var/lib/custom-hermes/oci-install-state"
    assert expected in env_file.read_text(encoding="utf-8").splitlines()
    subprocess.run(["bash", "-ec", shell], check=True, capture_output=True, text=True)
    lines = env_file.read_text(encoding="utf-8").splitlines()
    assert lines.count(expected) == 1
    assert lines[:2] == ["# operator settings", "DISCORD_BOT_TOKEN=test-fixture"]
    assert env_file.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(sys.platform == "win32", reason="OCI installer requires POSIX Bash and paths")
def test_oci_installer_removes_only_its_drop_ins_when_encryption_is_disabled(tmp_path: Path) -> None:
    install = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    cleanup = install[install.index("\nfor entry in hermes-secretary-minimal.service:gateway") :
                      install.index("\nsystemctl daemon-reload")]
    cleanup = cleanup.replace("/etc/systemd/system", str(tmp_path))
    units = ("hermes-secretary-minimal.service", "opencodex.service", "hermes-secretary-registry-applier.service")
    for unit in units:
        drop_ins = tmp_path / f"{unit}.d"
        drop_ins.mkdir()
        (drop_ins / "20-credentials.conf").touch()
        (drop_ins / "40-operator.conf").touch()
    subprocess.run(["bash", "-ec", "OCI_ENCRYPTED_CREDENTIALS=0\n" + cleanup], check=True)
    assert sorted(path.name for path in tmp_path.glob("*/*")) == ["40-operator.conf"] * len(units)


def test_all_primary_units_apply_baseline_hardening() -> None:
    assert {unit.name for unit in SYSTEMD.glob("*.service")} == {"opencodex.service"}
    units = sorted(SYSTEMD.glob("*.service")) + [OCI_UNIT]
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
    gateway = OCI_UNIT.read_text(encoding="utf-8")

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


def test_install_script_provisions_bot_desktop_for_enabled_profiles() -> None:
    # config/bot_desktop.yml enables profiles by default, so a default install
    # must provision their packages; INSTALL_BOT_DESKTOP=0 is the explicit opt-out.
    text = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    probe = 'BOT_DESKTOP_PROFILE_COUNT="$('
    guard = (
        'if [[ "${INSTALL_BOT_DESKTOP:-auto}" == "1" || '
        '( "${INSTALL_BOT_DESKTOP:-auto}" == "auto" && "${BOT_DESKTOP_PROFILE_COUNT}" != "0" ) ]]; then'
    )
    assert text.count(probe) == 1
    probe_block = text[text.index(probe) : text.index(guard)]
    assert "bot_desktop.yml" in probe_block and "enabled_profiles" in probe_block
    assert text.count(guard) == 1
    assert text.count("computer-use screen install") == 1
    block = text[text.index(guard) :]
    assert block.split("\nfi\n", 1)[0].count("computer-use screen install -y") == 1
    env_example = (ROOT / "deployment" / "oci" / "gateway.env.example").read_text(encoding="utf-8")
    assert "INSTALL_BOT_DESKTOP" in env_example


def test_install_script_requires_supermemory_key_when_opted_in() -> None:
    text = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    opt_in = text.index('if [[ "${SECRETARY_INSTALL_SUPERMEMORY:-0}" == "1" ]]; then')
    block = text[opt_in : text.index("\nfi\n", opt_in)]
    # Fail before installing/enabling the provider without its credential.
    assert '-z "${SUPERMEMORY_API_KEY:-}"' in block
    assert block.index("SUPERMEMORY_API_KEY") < block.index("SUPERMEMORY_PIN=")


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
def test_oci_units_allow_pi_worktree_writes_and_installed_reads() -> None:
    minimal = (ROOT / "deployment" / "oci" / "hermes-secretary-minimal.service").read_text(
        encoding="utf-8"
    )
    retention = (
        ROOT / "deployment" / "oci" / "hermes-secretary-calendar-retention.service"
    ).read_text(encoding="utf-8")

    assert "ReadWritePaths=/var/lib/hermes-secretary/pi" in minimal
    for text in (minimal, retention):
        assert any(
            line.startswith("ReadOnlyPaths=") and "/opt/hermes-secretary" in line
            for line in text.splitlines()
        )

def test_oci_gateway_env_uses_canonical_runtime_defaults() -> None:
    env = (ROOT / "deployment" / "oci" / "gateway.env.example").read_text(
        encoding="utf-8"
    )
    expected = {
        "PI_REPO_ROOT": "/var/lib/hermes-secretary/pi/repo",
        "PI_WORKTREE_ROOT": "/var/lib/hermes-secretary/pi/worktrees",
        "MAIL_REFERENCE_DB": "/var/lib/hermes-secretary/mail/references.db",
        "SHARED_REFERENCE_DB": "/var/lib/hermes-secretary/shared/references.db",
        "ARTIFACT_ROOT": "/var/lib/hermes-secretary/artifacts",
        "OBSIDIAN_VAULT": "/var/lib/hermes-secretary/obsidian-vault",
    }
    for name, value in expected.items():
        assert f"{name}={value}" in env


def test_oci_minimal_unit_allows_canonical_artifact_and_vault_writes() -> None:
    minimal = (ROOT / "deployment" / "oci" / "hermes-secretary-minimal.service").read_text(
        encoding="utf-8"
    )
    assert (
        "ReadWritePaths=/var/lib/hermes-secretary/artifacts "
        "/var/lib/hermes-secretary/obsidian-vault"
    ) in minimal


def test_governance_audit_path_is_created_and_writable() -> None:
    """Approval audit must land under an installed, ProtectSystem-writable path."""
    import importlib.util

    plugin_path = ROOT / "plugins" / "secretary_governance" / "__init__.py"
    spec = importlib.util.spec_from_file_location("gov_audit_path", plugin_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    audit_dir = module.DEFAULT_AUDIT_DIR
    assert audit_dir.startswith("/var/lib/hermes-secretary/")
    assert audit_dir != "/var/lib/hermes-secretary/audit"

    install = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    minimal = (ROOT / "deployment" / "oci" / "hermes-secretary-minimal.service").read_text(
        encoding="utf-8"
    )
    # Either create+allow a dedicated audit dir, or reuse an existing writable state path.
    relative = audit_dir.removeprefix("/var/lib/hermes-secretary/").strip("/")
    top = relative.split("/", 1)[0]
    assert f"/var/lib/hermes-secretary/{top}" in install
    assert any(
        line.startswith("ReadWritePaths=") and f"/var/lib/hermes-secretary/{top}" in line
        for line in minimal.splitlines()
    )
def test_github_review_ledger_is_created_and_writable() -> None:
    """The reviewer cron pre-run script writes the ledger inside the gateway sandbox."""
    from runtime.github_review import DEFAULT_PENDING_LEDGER

    ledger_dir = DEFAULT_PENDING_LEDGER.parent.as_posix()
    install = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    assert ledger_dir in install
    assert any(
        line.startswith("ReadWritePaths=") and ledger_dir in line.split("=", 1)[1].split()
        for line in OCI_UNIT.read_text(encoding="utf-8").splitlines()
    )


def test_runbook_state_backup_is_owner_only() -> None:
    runbook = (ROOT / "deployment" / "runbook.md").read_text(encoding="utf-8")
    backup = runbook[runbook.index("1. Before upgrading") : runbook.index("2. Upgrade Hermes")]
    # tar creates the archive with the caller's umask; root's 022 makes it world-readable.
    assert "sudo sh -c 'umask 077 && tar -czf" in backup
    assert "sudo tar -czf" not in backup


def test_smoke_test_accepts_pi_repository_from_oci_hermes_checkout() -> None:
    smoke = (ROOT / "deployment" / "oci" / "smoke-test.sh").read_text(encoding="utf-8")
    install = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    assert "PI_EXPECTED_COMMIT" not in smoke
    assert 'runuser --user hermes -- git -C "${PI_REPO_ROOT}" rev-parse HEAD' in smoke
    assert 'runuser --user hermes -- test -w "${PI_REPO_ROOT}"' in smoke
    assert 'runuser --user hermes -- git -C "${PI_REPO_ROOT}" rev-parse --git-dir' in install


def test_install_script_deploys_canonical_policy_directory() -> None:
    text = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    # policy/ ships inside the secretary package sync, which keeps files the
    # Bot Admin registry applier has written (.registry-managed).
    assert 'tar -C "${REPO_ROOT}" "${package_excludes[@]}" -cf - . | tar -C "${PREFIX}"' in text
    assert ".registry-managed" in text
    assert '"${PREFIX}/policy"' in text


def test_install_script_drops_obsolete_prompt_files_after_the_package_sync() -> None:
    """The tar overlay never deletes files, and the validator rejects a leftover system-prompt.md."""
    text = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    sync = text.index('tar -C "${REPO_ROOT}" "${package_excludes[@]}" -cf - . | tar -C "${PREFIX}"')
    cleanup = text.index('rm -f -- "${PREFIX}"/profiles/*/system-prompt.md')
    assert sync < cleanup < text.index('chown -R root:root "${PREFIX}/runtime"')


def test_install_script_copies_mail_agent_as_top_level_packages() -> None:
    text = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")

    assert 'for package_name in mail_tool mail_adapter; do' in text
    assert (
        '"${REPO_ROOT}/tools/Mail-agent/${package_name}" "${PREFIX}/lib/"'
        in text
    )
    assert 'export PYTHONPATH="${PREFIX}:${PREFIX}/lib' in text
    assert 'cp -a "${REPO_ROOT}/tools/Mail-agent" "${PREFIX}/lib/"' not in text


def test_deployed_plugin_manifests_pin_hermes_compatibility() -> None:
    manifests = sorted((ROOT / "plugins").glob("*/plugin.yaml"))
    assert manifests

    for manifest_path in manifests:
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        assert manifest["compatibility"] == HERMES_COMPATIBILITY, manifest_path


def test_oci_scripts_run_runtime_checks_from_installed_prefix() -> None:
    install = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    smoke = (ROOT / "deployment" / "oci" / "smoke-test.sh").read_text(encoding="utf-8")

    assert 'cd "${PREFIX}"' in install
    assert 'cd "${PREFIX}"' in smoke


def test_installer_requires_gh_and_installs_reviewer_skill() -> None:
    script = (ROOT / "deployment/oci/install.sh").read_text(encoding="utf-8")
    assert "if ! command -v gh >/dev/null 2>&1; then" in script
    assert "GitHub CLI (gh) is required" in script
    assert '"${REPO_ROOT}/services/skills/github-pr-review/SKILL.md"' in script
    assert '"${HERMES_HOME}/profiles/reviewer/skills/github-pr-review/SKILL.md"' in script
    assert 'install -d -o hermes -g hermes -m 0750 "${HERMES_HOME}/profiles/reviewer/skills/github-pr-review"' in script
    assert "secretary_github_review" in script
    readme = (ROOT / "deployment/oci/README.md").read_text(encoding="utf-8")
    assert "GitHub CLI (`gh`)" in readme
    runbook = (ROOT / "deployment/runbook.md").read_text(encoding="utf-8")
    assert "hermes -p reviewer skills list" in runbook
