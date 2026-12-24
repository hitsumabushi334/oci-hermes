"""Privileged registry applier: consumes approved requests from the spool."""

from __future__ import annotations

import json
import logging
import os
import stat
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1]))

from registry_fixtures import TRAVEL, copy_design_root  # noqa: E402
from runtime import config, preflight
from runtime.control_plane import ControlPlane, ControlPlaneError  # noqa: E402
from runtime.registry import POLICY_PROFILES, PROFILES, plan_discord_channel, plan_registry  # noqa: E402
from runtime.registry_applier import (  # noqa: E402
    DiscordChannelClient,
    apply_request,
    enqueue_request,
    refresh_managed_profile_metadata,
)

APPROVAL = {"approver": "ops-lead", "plan_id": "plan_" + "a" * 32}
RELEASE_PROFILES = Path(__file__).resolve().parents[1] / PROFILES


class _Discord:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple] = []

    def create(self, name: str) -> str:
        self.calls.append(("create", name))
        if self.fail:
            raise RuntimeError("discord down")
        return "987654321"

    def archive(self, channel_id: str) -> None:
        self.calls.append(("archive", channel_id))


class _Hooks:
    def __init__(self) -> None:
        self.regenerated = 0
        self.restarted = 0

    def regenerate(self) -> None:
        self.regenerated += 1

    def restart(self) -> None:
        self.restarted += 1


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    return copy_design_root(tmp_path)


def _run(root: Path, request: Path, discord=None, hooks=None) -> dict:
    """Apply with verification passed; approval checks have their own tests below."""
    hooks = hooks or _Hooks()
    return apply_request(
        request,
        root=root,
        discord=discord or _Discord(),
        regenerate=hooks.regenerate,
        restart=hooks.restart,
        verify=lambda payload: None,
    )


def test_request_is_applied_regenerated_and_restarted(root: Path, tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    request = enqueue_request(plan_registry(root, TRAVEL), spool, approval=APPROVAL)
    hooks = _Hooks()

    result = _run(root, request, hooks=hooks)

    assert result["status"] == "applied"
    assert "travel" in yaml.safe_load((root / "config/profiles.yml").read_text(encoding="utf-8"))["profiles"]
    assert (hooks.regenerated, hooks.restarted) == (1, 1)
    assert json.loads(request.with_suffix(".result.json").read_text(encoding="utf-8"))["status"] == "applied"


def test_created_channel_id_replaces_the_pending_route(root: Path, tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    _run(root, enqueue_request(plan_registry(root, TRAVEL), spool, approval=APPROVAL))
    request = enqueue_request(
        plan_discord_channel(root, {"action": "create", "name": "travel", "profile_id": "travel"}),
        spool,
        approval=APPROVAL,
    )
    discord = _Discord()

    result = _run(root, request, discord=discord)

    assert result["status"] == "applied"
    assert discord.calls == [("create", "travel")]
    routes = yaml.safe_load((root / "config/discord-routes.yml").read_text(encoding="utf-8"))["routes"]
    [route] = [item for item in routes if item["name"] == "travel-channel"]
    assert route["chat_id"] == "987654321"


def test_stale_request_is_rejected_without_writes(root: Path, tmp_path: Path) -> None:
    request = enqueue_request(plan_registry(root, TRAVEL), tmp_path / "spool", approval=APPROVAL)
    profiles = root / "config/profiles.yml"
    profiles.write_text(profiles.read_text(encoding="utf-8") + "\n# edited after preview\n", encoding="utf-8")
    before = profiles.read_text(encoding="utf-8")
    hooks = _Hooks()

    result = _run(root, request, hooks=hooks)

    assert result["status"] == "stale"
    assert profiles.read_text(encoding="utf-8") == before
    assert (hooks.regenerated, hooks.restarted) == (0, 0)


def test_discord_failure_writes_nothing(root: Path, tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    _run(root, enqueue_request(plan_registry(root, TRAVEL), spool, approval=APPROVAL))
    routes_before = (root / "config/discord-routes.yml").read_text(encoding="utf-8")
    request = enqueue_request(
        plan_discord_channel(root, {"action": "create", "name": "travel", "profile_id": "travel"}),
        spool,
        approval=APPROVAL,
    )
    hooks = _Hooks()

    result = _run(root, request, discord=_Discord(fail=True), hooks=hooks)

    assert result["status"] == "failed"
    assert (root / "config/discord-routes.yml").read_text(encoding="utf-8") == routes_before
    assert hooks.restarted == 0


def test_invalid_result_is_rolled_back(root: Path, tmp_path: Path) -> None:
    request = enqueue_request(plan_registry(root, TRAVEL), tmp_path / "spool", approval=APPROVAL)
    payload = json.loads(request.read_text(encoding="utf-8"))
    # Tamper after approval: a toolset the validator rejects.
    payload["files"]["config/toolsets.yml"] = payload["files"]["config/toolsets.yml"].replace(
        "secretary_current_datetime\n", "terminal\n", 1
    )
    request.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    def snapshot() -> dict:
        return {
            name: (root / name).read_text(encoding="utf-8") if (root / name).is_file() else None
            for name in payload["files"]
        }

    originals = snapshot()
    hooks = _Hooks()

    result = _run(root, request, hooks=hooks)

    assert result["status"] in {"rejected", "rolled_back"}
    assert snapshot() == originals
    assert hooks.restarted == 0


def test_discord_client_uses_rest_api_and_never_logs_token(caplog) -> None:
    sent: list = []

    class _Response:
        def __init__(self, body: dict) -> None:
            self._body = json.dumps(body).encode("utf-8")

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def opener(request, timeout=None):
        sent.append((request.get_method(), request.full_url, request.headers, request.data))
        return _Response({"id": "555"})

    caplog.set_level(logging.DEBUG)
    client = DiscordChannelClient(token="secret-bot-token", guild_id="guild-1", opener=opener)

    assert client.create("travel") == "555"
    client.archive("555")

    method, url, headers, data = sent[0]
    assert (method, url) == ("POST", "https://discord.com/api/v10/guilds/guild-1/channels")
    assert json.loads(data)["name"] == "travel"
    assert {entry[0] for entry in sent[1:]} >= {"PATCH", "PUT"}
    assert all("secret-bot-token" not in record.getMessage() for record in caplog.records)


def test_applied_files_are_recorded_so_reinstall_preserves_them(root: Path, tmp_path: Path) -> None:
    request = enqueue_request(plan_registry(root, TRAVEL), tmp_path / "spool", approval=APPROVAL)

    _run(root, request)

    managed = (root / ".registry-managed").read_text(encoding="utf-8").split()
    assert {"config/profiles.yml", "policy/profiles.yml", "profiles/travel/SOUL.md"} <= set(managed)
    assert "profiles/travel/system-prompt.md" not in managed
    soul = (root / "profiles" / "travel" / "SOUL.md").read_text(encoding="utf-8")
    assert "secretary_current_datetime" in soul, "the operating contract lives in SOUL.md"
    assert managed == sorted(set(managed))


def test_install_script_preserves_registry_managed_files() -> None:
    script = (Path(__file__).parents[1] / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")

    assert ".registry-managed" in script
    assert "refresh_managed_profile_metadata(Path.cwd(), Path(sys.argv[1]))" in script
    assert "hermes-secretary-registry-applier.path" in script


def test_refresh_managed_profile_pins_preserves_registration(root: Path, tmp_path: Path) -> None:
    request = enqueue_request(plan_registry(root, TRAVEL), tmp_path / "spool", approval=APPROVAL)
    assert _run(root, request)["status"] == "applied"
    manifest = root / ".registry-managed"
    managed = manifest.read_bytes()
    old_pin = {
        "version": "0.22.4",
        "release": "2026.9.24",
        "commit": "4d04303818b61bf3aa09278af48356315515965b",
    }
    original_docs = {}
    for relative in (PROFILES, POLICY_PROFILES):
        path = root / relative
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert "travel" in document["profiles"]
        original_docs[relative] = document
        path.write_text(yaml.safe_dump({**document, "hermes": old_pin}), encoding="utf-8")

    plane = ControlPlane(registry_root=root, audit_db=tmp_path / "audit.db")
    candidates = {
        "registry": {"action": "unregister", "profile_id": "travel"},
        "discord_channel": {
            "action": "bind", "profile_id": "travel", "name": "travel", "channel_id": "123"
        },
    }
    for operation, candidate in candidates.items():
        with pytest.raises(ControlPlaneError, match=r"config/profiles\.yml\.hermes\.version"):
            plane.preview(operation, candidate)

    refresh_managed_profile_metadata(root, RELEASE_PROFILES)

    for relative, document in original_docs.items():
        assert yaml.safe_load((root / relative).read_text(encoding="utf-8")) == document
    assert manifest.read_bytes() == managed
    for operation, candidate in candidates.items():
        assert plane.preview(operation, candidate)["status"] == "preview"


@pytest.mark.parametrize(
    ("old_providers", "blocked_profile"),
    [
        (["cursor", "opencodex"], "general"),
        (["cursor", "opencodex", "claude-subscription-directsdk-experimental"], "calendar"),
    ],
)
def test_managed_provider_allowlist_refresh_unblocks_preflight(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    old_providers: list[str], blocked_profile: str,
) -> None:
    request = enqueue_request(plan_registry(root, TRAVEL), tmp_path / "spool", approval=APPROVAL)
    assert _run(root, request)["status"] == "applied"
    models_path = root / "config" / "models.yml"
    models = yaml.safe_load(models_path.read_text(encoding="utf-8"))
    models["model_aliases"]["opencode-go-deepseek-v4-1-flash@1"].update(
        provider_id="opencode-go", upstream_model="deepseek-v4.1-flash"
    )
    models_path.write_text(yaml.safe_dump(models), encoding="utf-8")
    path = root / PROFILES
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["profile_defaults"]["allowed_model_providers"] = old_providers
    document["profiles"]["travel"]["allowed_model_providers"] = old_providers
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_DIR", root / "config")
    monkeypatch.setattr(preflight, "_CONFIG_DIR", root / "config")
    with pytest.raises(preflight.PreflightError, match=f"{blocked_profile} does not allow model provider"):
        preflight._validate_model_registry()

    refresh_managed_profile_metadata(root, RELEASE_PROFILES)

    count, _, providers = preflight._validate_model_registry()
    assert count == len(document["profiles"])
    assert "claude-subscription-directsdk-experimental" in providers
    assert "opencode-go" in providers
    current = yaml.safe_load(path.read_text(encoding="utf-8"))
    allowed = current["profile_defaults"]["allowed_model_providers"]
    assert current["profiles"]["travel"] == {
        **document["profiles"]["travel"], "allowed_model_providers": allowed,
    }
    plane = ControlPlane(registry_root=root, audit_db=tmp_path / "audit.db")
    assert plane.preview("registry", {"action": "unregister", "profile_id": "travel"})["status"] == "preview"


@pytest.mark.skipif(os.name != "posix", reason="requires Unix ownership, file modes and umask")
def test_refresh_managed_profile_pins_preserves_metadata_and_repairs_root_only_modes(root: Path) -> None:
    (root / ".registry-managed").write_text(f"{PROFILES}\n{POLICY_PROFILES}\n", encoding="utf-8")
    stale = root / PROFILES
    document = yaml.safe_load(stale.read_text(encoding="utf-8"))
    document["hermes"]["version"] = "0.22.4"
    stale.write_text(yaml.safe_dump(document), encoding="utf-8")
    other_group = next((group for group in os.getgroups() if group != stale.stat().st_gid), None)
    if other_group is not None:
        os.chown(stale, -1, other_group)
    stale.chmod(0o664)
    current = root / POLICY_PROFILES
    current_bytes = current.read_bytes()
    current.chmod(0o600)
    owners = {path: (path.stat().st_uid, path.stat().st_gid) for path in (stale, current)}

    previous_umask = os.umask(0o077)
    try:
        refresh_managed_profile_metadata(root, RELEASE_PROFILES)
    finally:
        os.umask(previous_umask)

    assert yaml.safe_load(stale.read_text(encoding="utf-8"))["hermes"]["version"] != "0.22.4"
    assert stat.S_IMODE(stale.stat().st_mode) == 0o664
    assert stat.S_IMODE(current.stat().st_mode) == 0o644
    assert current.read_bytes() == current_bytes
    assert {path: (path.stat().st_uid, path.stat().st_gid) for path in (stale, current)} == owners


# --- approval verification at the privileged boundary -------------------------------


def _approved_request(root: Path, tmp_path: Path):
    from runtime.approval_token import ApprovalService
    from runtime.control_plane import ControlPlane

    gateway_approval = ApprovalService(secret=b"s" * 32, db_path=tmp_path / "gateway.db")
    plane = ControlPlane(
        ops=None,
        audit_db=tmp_path / "audit.db",
        approval_service=gateway_approval,
        registry_root=root,
        registry_spool=tmp_path / "spool",
    )
    preview = plane.preview("registry", TRAVEL)
    token = gateway_approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    plane.apply("registry", preview["plan_id"], approval_id=token)
    [request] = list((tmp_path / "spool").glob("req_*.json"))
    return request


def _applier_approval(tmp_path: Path, secret: bytes = b"s" * 32):
    from runtime.approval_token import ApprovalService

    return ApprovalService(secret=secret, db_path=tmp_path / "applier.db")


def test_verify_request_accepts_an_approved_plan_once(root: Path, tmp_path: Path) -> None:
    from runtime.registry_applier import RequestRejected, verify_request

    request = _approved_request(root, tmp_path)
    payload = json.loads(request.read_text(encoding="utf-8"))
    approval = _applier_approval(tmp_path)

    verify_request(payload, root=root, approval=approval)
    with pytest.raises(RequestRejected):
        verify_request(payload, root=root, approval=approval)


@pytest.mark.parametrize("tamper", ["files", "candidate", "token", "secret"])
def test_verify_request_rejects_unapproved_or_altered_requests(root: Path, tmp_path: Path, tamper: str) -> None:
    from runtime.registry_applier import RequestRejected, verify_request

    request = _approved_request(root, tmp_path)
    payload = json.loads(request.read_text(encoding="utf-8"))
    secret = b"s" * 32
    if tamper == "files":
        payload["files"]["config/toolsets.yml"] += "\n# injected\n"
    elif tamper == "candidate":
        payload["candidate"]["allowed_capabilities"] = ["host.admin"]
    elif tamper == "token":
        payload["approval_token"] = payload["approval_token"][:-4] + "AAAA"
    else:
        secret = b"x" * 32

    with pytest.raises(RequestRejected):
        verify_request(payload, root=root, approval=_applier_approval(tmp_path, secret))


def test_apply_request_rejects_a_request_that_fails_verification(root: Path, tmp_path: Path) -> None:
    from runtime.registry_applier import RequestRejected

    request = enqueue_request(plan_registry(root, TRAVEL), tmp_path / "spool", approval=APPROVAL)
    before = (root / "config/profiles.yml").read_text(encoding="utf-8")
    hooks = _Hooks()

    def deny(payload):
        raise RequestRejected("not approved")

    result = apply_request(
        request, root=root, discord=_Discord(), regenerate=hooks.regenerate, restart=hooks.restart, verify=deny
    )

    assert result["status"] == "rejected"
    assert (root / "config/profiles.yml").read_text(encoding="utf-8") == before
    assert hooks.restarted == 0


# --- restart request post-status / fail-closed verification ---------------------


def _restart_request(tmp_path: Path) -> Path:
    from runtime.registry_applier import DEFAULT_RESTART_UNIT, enqueue_restart_request

    return enqueue_restart_request(
        tmp_path / "spool",
        unit=DEFAULT_RESTART_UNIT,
        approval=APPROVAL,
    )


def test_apply_restart_request_fails_when_unit_inactive(tmp_path: Path) -> None:
    from runtime.registry_applier import apply_restart_request

    request = _restart_request(tmp_path)
    result = apply_restart_request(
        request,
        verify=lambda _payload: None,
        restart_cmd=lambda _unit: None,
        is_active=lambda _unit: "inactive",
        gateway_status=lambda: "Gateway is running",
        ready_timeout=0,
    )

    assert result["status"] == "failed"
    assert result["post_status"]["unit_active"] == "inactive"
    assert "Gateway is running" in result["post_status"]["gateway_status"]


def test_apply_restart_request_waits_for_gateway_readiness(tmp_path: Path) -> None:
    # Type=simple units report active before Hermes finishes loading; a slow but
    # healthy start must not be recorded as a failed (approval-consuming) restart.
    from runtime.registry_applier import apply_restart_request

    now = [0.0]
    units = iter(["activating", "active", "active"])
    gateways = iter(["Gateway is not running", "Gateway is running"])
    result = apply_restart_request(
        _restart_request(tmp_path),
        verify=lambda _payload: None,
        restart_cmd=lambda _unit: None,
        is_active=lambda _unit: next(units),
        gateway_status=lambda: next(gateways),
        ready_timeout=30,
        clock=lambda: now[0],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
    )

    assert result["status"] == "applied"


def test_apply_restart_request_gives_up_after_the_readiness_timeout(tmp_path: Path) -> None:
    from runtime.registry_applier import apply_restart_request

    now = [0.0]
    result = apply_restart_request(
        _restart_request(tmp_path),
        verify=lambda _payload: None,
        restart_cmd=lambda _unit: None,
        is_active=lambda _unit: "active",
        gateway_status=lambda: "Gateway is not running",
        ready_timeout=30,
        clock=lambda: now[0],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
    )

    assert result["status"] == "failed"
    assert 30 <= now[0] < 40


def test_apply_restart_request_fails_when_gateway_reports_down(tmp_path: Path) -> None:
    from runtime.registry_applier import apply_restart_request

    request = _restart_request(tmp_path)
    result = apply_restart_request(
        request,
        verify=lambda _payload: None,
        restart_cmd=lambda _unit: None,
        is_active=lambda _unit: "active",
        gateway_status=lambda: "Gateway is not running",
        ready_timeout=0,
    )

    assert result["status"] == "failed"
    assert result["post_status"]["unit_active"] == "active"
    assert "not running" in result["post_status"]["gateway_status"].lower()


def test_apply_restart_request_applied_only_when_unit_active_and_gateway_up(
    tmp_path: Path,
) -> None:
    from runtime.registry_applier import apply_restart_request

    request = _restart_request(tmp_path)
    result = apply_restart_request(
        request,
        verify=lambda _payload: None,
        restart_cmd=lambda _unit: None,
        is_active=lambda _unit: "active",
        gateway_status=lambda: "Gateway is running",
        ready_timeout=0,
    )

    assert result["status"] == "applied"
    assert result["post_status"] == {
        "unit_active": "active",
        "gateway_status": "Gateway is running",
    }


def test_gateway_status_probe_uses_hermes_bin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from runtime import registry_applier

    monkeypatch.setenv("HERMES_BIN", "/opt/hermes/venv/bin/hermes")
    seen: list[list[str]] = []

    def fake_run(argv, **kwargs):
        seen.append(list(argv))

        class _Completed:
            returncode = 0
            stdout = "Gateway is running"
            stderr = ""

        return _Completed()

    monkeypatch.setattr(registry_applier.subprocess, "run", fake_run)
    request = _restart_request(tmp_path)
    result = registry_applier.apply_restart_request(
        request,
        verify=lambda _payload: None,
        restart_cmd=lambda _unit: None,
        is_active=lambda _unit: "active",
    )

    assert result["status"] == "applied"
    assert seen
    assert seen[-1][:3] == ["/opt/hermes/venv/bin/hermes", "gateway", "status"]


def test_process_spool_requires_verify_restart(root: Path, tmp_path: Path) -> None:
    from runtime.registry_applier import process_spool

    with pytest.raises(TypeError):
        process_spool(
            tmp_path / "spool",
            root=root,
            discord=_Discord(),
            regenerate=lambda: None,
            restart=lambda: None,
            verify=lambda _payload: None,
        )


def test_main_regenerates_config_as_unprivileged_gateway_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The applier runs as root, but HERMES_HOME is writable by the gateway user;
    # regenerating as root would follow symlinks planted there.
    from runtime import registry_applier

    calls: list[tuple[list[str], dict]] = []
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "token")
    monkeypatch.setenv("DISCORD_GUILD_ID", "1")
    monkeypatch.setattr(
        registry_applier.subprocess, "run", lambda argv, **kw: calls.append((argv, kw))
    )

    def fake_process_spool(_spool, *, regenerate, **_kw):
        regenerate()
        return []

    monkeypatch.setattr(registry_applier, "process_spool", fake_process_spool)
    registry_applier.main(
        ["--spool", str(tmp_path / "spool"), "--nonce-db", str(tmp_path / "nonce.db")]
    )

    (argv, kwargs), = calls
    assert "runtime.config" in argv
    assert kwargs.get("user") == "hermes"
    assert kwargs.get("group") == "hermes"
    assert kwargs.get("extra_groups") == []


def test_process_spool_rejects_restart_when_verify_restart_denies(
    root: Path, tmp_path: Path
) -> None:
    from runtime.registry_applier import RequestRejected, process_spool

    request = _restart_request(tmp_path)
    restarted: list[str] = []

    def deny(_payload):
        raise RequestRejected("restart not approved")

    results = process_spool(
        tmp_path / "spool",
        root=root,
        discord=_Discord(),
        regenerate=lambda: None,
        restart=lambda: None,
        verify=lambda _payload: None,
        verify_restart=deny,
        restart_cmd=lambda unit: restarted.append(unit),
        is_active=lambda _unit: "active",
        gateway_status=lambda: "Gateway is running",
    )

    assert results == [
        {
            "request_id": request.stem,
            "status": "rejected",
            "reason": "restart not approved",
            "finished_at": results[0]["finished_at"],
            "post_status": {},
        }
    ]
    assert restarted == []
