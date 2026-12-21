import io
import json
import os
from pathlib import Path

import pytest

from deployment.oci import oci_credentials as credentials
from runtime.profile_env import set_profile_env


@pytest.fixture
def inputs():
    return {
        "DISCORD_BOT_TOKEN": "test-discord",
        "GEMINI_API_KEY": "test-gemini",
        "GOOGLE_CALENDAR_ID": "demo",
        "GOOGLE_SERVICE_ACCOUNT_JSON": json.dumps({"type": "service_account", "key": "example\n'string"}),
        "OPENCODE_API_KEY": "test-opencode",
        "TAVILY_API_KEY": "test-tavily",
        "PARALLEL_API_KEY": "test-parallel",
    }


def test_packs_credentials_by_consumer(inputs):
    bundles = credentials.pack(inputs)
    gateway = json.loads(bundles["gateway.json"])
    assert gateway.keys() == credentials.GATEWAY_KEYS
    assert len(gateway["API_SERVER_KEY"]) >= 16
    assert json.loads(bundles["opencodex.json"]) == {"OPENCODE_API_KEY": "test-opencode"}
    assert bundles["profile.env"] == f"HERMES_OPENCODEX_KEY='{gateway['HERMES_OPENCODEX_KEY']}'\n"
    assert bundles["calendar.env"].startswith("GOOGLE_CALENDAR_ID='demo'\n")
    assert "TAVILY_API_KEY" not in bundles["calendar.env"]
    assert "GOOGLE_SERVICE_ACCOUNT_JSON" not in bundles["researcher.env"]
    assert "PARALLEL_API_KEY='test-parallel'\n" in bundles["researcher.env"]
    assert credentials.dotenv({"TEST": "a\\b'c"}) == "TEST='a\\\\b\\'c'\n"


def test_rejects_invalid_input_without_reporting_value():
    with pytest.raises(ValueError, match="Invalid newline in credential"):
        credentials.read_values(io.StringIO('{"KEY":"dummy\\nvalue"}'), {"KEY"})
    with pytest.raises(ValueError, match="Unexpected credential keys"):
        credentials.read_values(io.StringIO('{"PATH":"test"}'), {"KEY"})


@pytest.mark.skipif(os.name == "nt", reason="OCI profile links require Linux symlinks")
def test_profile_links_are_idempotent_and_never_replace_credentials(tmp_path):
    target = tmp_path / "service"
    target.mkdir()
    for name in ("general", "calendar", "researcher"):
        profile = tmp_path / "profiles" / name
        profile.mkdir(parents=True)
        (profile / "config.yaml").touch()
        (profile / ".env").touch()
    research = tmp_path / "profiles/researcher/.env"
    research.write_text("existing\n", encoding="utf-8")
    with pytest.raises(ValueError, match="existing profile credentials"):
        credentials.link_profiles(tmp_path, target)
    assert not (tmp_path / "profiles/general/.env").is_symlink()
    research.write_text("", encoding="utf-8")
    credentials.link_profiles(tmp_path, target)
    credentials.link_profiles(tmp_path, target)
    for name, bundle in {"general": "profile.env", "calendar": "calendar.env", "researcher": "researcher.env"}.items():
        assert (tmp_path / "profiles" / name / ".env").readlink() == target / bundle

    credential = target / "researcher.env"
    credential.write_text("TAVILY_API_KEY='test'\n", encoding="utf-8")
    set_profile_env(research.parent, "UNKNOWN", None)
    with pytest.raises(PermissionError, match="linked profile"):
        set_profile_env(research.parent, "TAVILY_API_KEY", None)
    assert research.is_symlink()
    assert credential.read_text(encoding="utf-8") == "TAVILY_API_KEY='test'\n"
    assert not list(research.parent.glob(".env.*.tmp"))


def test_encrypted_mode_blocks_plaintext_writes_in_new_profiles(tmp_path, monkeypatch):
    monkeypatch.setenv("OCI_ENCRYPTED_CREDENTIALS", "1")
    with pytest.raises(PermissionError, match="managed by systemd"):
        set_profile_env(tmp_path, "TAVILY_API_KEY", "test")
    assert not (tmp_path / ".env").exists()


@pytest.mark.skipif(os.name == "nt", reason="OCI credential permissions are POSIX")
@pytest.mark.parametrize("omitted", [None, "TAVILY_API_KEY", "PARALLEL_API_KEY"])
def test_encryption_passes_plaintext_only_on_stdin(inputs, tmp_path, monkeypatch, omitted):
    store = tmp_path / "store"
    monkeypatch.setattr(credentials, "STORE", store)
    monkeypatch.setattr(credentials, "ROOT_UID", os.getuid())
    payloads = {}

    def encrypt(args, *, input, text, check):
        assert args[:3] == ["systemd-creds", "encrypt", "--with-key=host"]
        assert args[4] == "-"
        output = Path(args[5])
        assert args[3] == f"--name={output.name}"
        payloads[output.name] = input
        output.write_bytes(b"encrypted")

    monkeypatch.setattr(credentials.subprocess, "run", encrypt)
    if omitted:
        del inputs[omitted]
    credentials.encrypt(io.StringIO(json.dumps(inputs)))
    assert json.loads(payloads["gateway.json"])["DISCORD_BOT_TOKEN"] == inputs["DISCORD_BOT_TOKEN"]
    assert store.stat().st_mode & 0o777 == 0o700
    assert {path.name for path in store.iterdir()} == payloads.keys()
    for path in store.iterdir():
        assert path.read_bytes() == b"encrypted"
        assert path.stat().st_mode & 0o777 == 0o600
    for key in credentials.RESEARCH_KEYS:
        assert (f"{key}=" in payloads["researcher.env"]) == (key in inputs)


def test_encryption_requires_at_least_one_research_key(inputs):
    for key in credentials.RESEARCH_KEYS:
        del inputs[key]
    with pytest.raises(ValueError, match="Provide TAVILY_API_KEY or PARALLEL_API_KEY"):
        credentials.encrypt(io.StringIO(json.dumps(inputs)))


def test_registry_reads_credentials_without_exporting_profile_key(inputs, tmp_path, monkeypatch):
    (tmp_path / "gateway.json").write_text(credentials.pack(inputs)["gateway.json"], encoding="utf-8")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    monkeypatch.delenv("HERMES_OPENCODEX_KEY", raising=False)
    captured = {}
    monkeypatch.setattr(os, "execvpe", lambda command, args, env: captured.update(env))
    credentials.execute("registry", ["test"])
    assert captured["DISCORD_BOT_TOKEN"] == "test-discord"
    assert "HERMES_OPENCODEX_KEY" not in captured


def test_gateway_loads_all_profile_bundles():
    directory = Path(credentials.__file__).parent / "credentials.d"
    lines = (directory / "gateway.conf").read_text(encoding="utf-8").splitlines()
    bundled = {"gateway.json", "profile.env", *credentials.PROFILE_CREDENTIALS.values()}
    assert {
        line.split("=", 1)[1].split(":", 1)[0]
        for line in lines if line.startswith("LoadCredentialEncrypted=")
    } == bundled


def test_services_and_install_link_use_installed_credential_helper():
    deployment = Path(credentials.__file__).parent
    installer = (deployment / "install.sh").read_text(encoding="utf-8")
    assignment = next(line for line in installer.splitlines() if line.strip().startswith("OCI_CREDENTIALS_HELPER="))
    helper = assignment.split("=", 1)[1]
    assert helper == "/usr/local/lib/hermes-secretary/oci_credentials.py"
    install = 'install -o root -g root -m 0644 "${SCRIPT_DIR}/oci_credentials.py" "${OCI_CREDENTIALS_HELPER}"'
    link = 'runuser -u hermes -- "${PYTHON_BIN}" "${OCI_CREDENTIALS_HELPER}" link "${HERMES_HOME}"'
    assert installer.index(install) < installer.index(link)
    for service in ("gateway", "opencodex", "registry"):
        dropin = (deployment / "credentials.d" / f"{service}.conf").read_text(encoding="utf-8")
        assert f"ExecStart=/opt/hermes/venv/bin/python {helper} {service} " in dropin


@pytest.mark.skipif(os.name == "nt", reason="OCI credential permissions are POSIX")
@pytest.mark.parametrize("purpose", ["gateway", "opencodex"])
def test_service_materializes_only_own_credentials(inputs, tmp_path, monkeypatch, purpose):
    source = tmp_path / "credentials"
    runtime = tmp_path / "runtime"
    home = tmp_path / "home"
    source.mkdir()
    runtime.mkdir(mode=0o700)
    profile = home / "profiles" / "researcher"
    profile.mkdir(parents=True)
    (profile / "config.yaml").touch()
    bundles = credentials.pack(inputs)
    for name, payload in bundles.items():
        (source / name).write_text(payload, encoding="utf-8")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(source))
    monkeypatch.setenv("RUNTIME_DIRECTORY", str(runtime))
    monkeypatch.setenv("HERMES_HOME", str(home))
    captured = {}
    monkeypatch.setattr(os, "execvpe", lambda command, args, env: captured.update(env))
    credentials.execute(purpose, ["test"])
    expected = set(bundles) - {"opencodex.json"} if purpose == "gateway" else {"opencodex.json"}
    assert {path.name for path in runtime.iterdir()} == expected
    for name in expected:
        path = runtime / name
        assert path.read_text(encoding="utf-8") == bundles[name]
        assert path.stat().st_mode & 0o777 == 0o600
    if purpose == "gateway":
        assert captured["DISCORD_BOT_TOKEN"] == "test-discord"
        assert "TAVILY_API_KEY" not in captured
        assert (profile / ".env").readlink() == runtime / "researcher.env"
    else:
        assert captured["OPENCODE_API_KEY"] == "test-opencode"
        assert not (profile / ".env").exists()
