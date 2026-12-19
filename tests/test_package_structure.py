from pathlib import Path

ROOT = Path(__file__).parents[1]
PROFILE_IDS = {
    "general",
    "worker",
    "bot_admin",
    "pi",
    "calendar",
    "mail",
    "researcher",
    "discussion",
    "discussion_moa",
    "analysis",
    "librarian",
    "briefing",
    "ops",
    "reviewer",
}


def test_package_exposes_implementation_entrypoints() -> None:
    """Break caught: shipping loose documents without an implementation index."""
    required = {
        "README.md",
        "architecture/architecture.md",
        "architecture/threat-model.md",
        "config/profiles.yml",
        "config/permissions.yml",
        "config/models.yml",
        "config/toolsets.yml",
        "policy/profiles.yml",
        "api/control-plane.openapi.yaml",
        "api/shared-reference.openapi.yaml",
        "api/cursor-direct-provider.openapi.yaml",
        "extensions/extensions.md",
        "cursor/README.md",
        "deployment/runbook.md",
        "testing/acceptance.md",
        "traceability.md",
        "要件定義書/hermes_secretary_requirements_v3_0.md",
    }

    missing = sorted(path for path in required if not (ROOT / path).is_file())

    assert missing == []


def test_every_initial_profile_has_prompt_layers() -> None:
    """Break caught: enabling a profile without its identity or operating contract."""
    actual_profiles = {
        path.name for path in (ROOT / "profiles").iterdir() if path.is_dir()
    }
    assert actual_profiles == PROFILE_IDS | {"common"}
    assert (ROOT / "profiles" / "persona.md").read_text(encoding="utf-8").strip()

    for profile_id in PROFILE_IDS:
        # Hermes reads only <profile home>/SOUL.md, so it is the single prompt file.
        assert (ROOT / "profiles" / profile_id / "SOUL.md").read_text(encoding="utf-8").strip()
        assert not (ROOT / "profiles" / profile_id / "system-prompt.md").exists()


def test_install_uses_runtime_prompt_composition_for_soul() -> None:
    install = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    smoke = (ROOT / "deployment" / "oci" / "smoke-test.sh").read_text(encoding="utf-8")
    # The only mention is the cleanup of a previous release's package files.
    cleanup = 'rm -f -- "${PREFIX}"/profiles/*/system-prompt.md'
    assert "system-prompt" not in install.replace(cleanup, "")
    assert "system-prompt" not in smoke
    assert 'runuser -u hermes -- "${PYTHON_BIN}" -m runtime.config --output "${HERMES_HOME}"' in install
    assert "${source_soul}" not in install, "only runtime.config should write the deployed SOUL"


def test_machine_contracts_are_present() -> None:
    """Break caught: documenting an interface without a consumable schema."""
    required_schemas = {
        "profiles.schema.json",
        "permissions.schema.json",
        "models.schema.json",
        "specialist-message.schema.json",
        "shared-reference.schema.json",
        "evidence-bundle.schema.json",
        "audit-event.schema.json",
    }
    actual = {path.name for path in (ROOT / "schemas").glob("*.json")}
    assert required_schemas <= actual
