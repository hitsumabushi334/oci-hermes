from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from runtime.approval_token import ApprovalService
from runtime.control_plane import ControlPlane, ControlPlaneError
from runtime.official_ops import OfficialHermesOps, OfficialOpError, OfficialOpUnsupported, argv_for


def test_profile_create_argv_is_official_hermes_cli() -> None:
    argv = argv_for(
        "bot",
        {"bot_id": "shopping", "display_name": "Shopping bot"},
        hermes_bin="/opt/hermes/venv/bin/hermes",
    )
    assert argv == [
        "/opt/hermes/venv/bin/hermes",
        "profile",
        "create",
        "shopping",
        "--description",
        "Shopping bot",
    ]


def test_profile_delete_argv_uses_yes_flag() -> None:
    argv = argv_for(
        "profile",
        {"profile_id": "shopping", "action": "delete"},
        hermes_bin="hermes",
    )
    assert argv == ["hermes", "profile", "delete", "shopping", "--yes"]


def test_profile_use_action_maps_to_hermes_profile_use() -> None:
    argv = argv_for("profile", {"profile_id": "shopping", "action": "use"}, hermes_bin="hermes")
    assert argv == ["hermes", "profile", "use", "shopping"]


def test_profile_enable_action_maps_to_hermes_profile_use() -> None:
    argv = argv_for("profile", {"profile_id": "shopping", "action": "enable"}, hermes_bin="hermes")
    assert argv == ["hermes", "profile", "use", "shopping"]


def test_profile_delete_action_maps_to_delete_yes() -> None:
    argv = argv_for("profile", {"profile_id": "shopping", "action": "delete"}, hermes_bin="hermes")
    assert argv == ["hermes", "profile", "delete", "shopping", "--yes"]


def test_profile_clone_is_unsupported_due_to_credential_copy() -> None:
    with pytest.raises(OfficialOpUnsupported, match="copies .env"):
        argv_for(
            "profile",
            {"profile_id": "shopping", "action": "clone", "source_profile_id": "generic_specialist"},
            hermes_bin="hermes",
        )


def test_profile_patch_is_unsupported_due_to_unverified_config_keys() -> None:
    with pytest.raises(OfficialOpUnsupported, match="config key names"):
        argv_for(
            "profile",
            {"profile_id": "shopping", "action": "patch", "patch": {"display_name": "Updated bot"}},
            hermes_bin="hermes",
        )


def test_profile_update_is_unsupported_due_to_unverified_config_keys() -> None:
    with pytest.raises(OfficialOpUnsupported, match="config key names"):
        argv_for(
            "profile",
            {"profile_id": "shopping", "action": "update", "patch": {"display_name": "Updated bot"}},
            hermes_bin="hermes",
        )


def test_profile_disable_is_unsupported_on_hermes_0_21_2() -> None:
    with pytest.raises(OfficialOpUnsupported, match="no disable profile subcommand"):
        argv_for("profile", {"profile_id": "shopping", "action": "disable"}, hermes_bin="hermes")


def test_channel_and_tool_are_unsupported_on_hermes_0_21_2() -> None:
    with pytest.raises(OfficialOpUnsupported, match="create_channel"):
        argv_for("channel", {"profile_id": "mail", "action": "create"}, hermes_bin="hermes")
    with pytest.raises(OfficialOpUnsupported, match="curses"):
        argv_for("tool", {"profile_id": "mail", "tool_name": "web", "action": "enable"}, hermes_bin="hermes")


def test_apply_bot_create_runs_official_profile_create(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        assert timeout == 60
        return subprocess.CompletedProcess(argv, 0, stdout="created shopping\n", stderr="")

    plane, approval = _configured_plane(tmp_path, runner)
    preview = plane.preview("bot", {"bot_id": "shopping", "display_name": "Shopping bot"})
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result = plane.apply("bot", preview["plan_id"], approval_id=token)
    assert result["status"] == "applied"
    assert result["success"] is True
    assert calls == [
        ["hermes", "profile", "create", "shopping", "--description", "Shopping bot"]
    ]


def test_apply_channel_is_explicitly_unsupported(tmp_path: Path) -> None:
    plane, approval = _configured_plane(tmp_path, lambda *_: pytest.fail("must not run"))
    preview = plane.preview(
        "channel",
        {"profile_id": "mail", "action": "create", "guild_id": "g", "channel_id": "c"},
    )
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result = plane.apply("channel", preview["plan_id"], approval_id=token)
    assert result["status"] == "unsupported_official_op"
    assert result["success"] is False
    assert "create_channel" in result["message"]


def test_apply_profile_patch_is_unsupported(tmp_path: Path) -> None:
    plane, approval = _configured_plane(tmp_path, lambda *_: pytest.fail("must not run"))
    preview = plane.preview(
        "profile",
        {"profile_id": "shopping", "action": "patch", "patch": {"display_name": "Renamed"}},
    )
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result = plane.apply("profile", preview["plan_id"], approval_id=token)
    assert result["status"] == "unsupported_official_op"
    assert result["verification"]["verified"] is False


def _configured_plane(tmp_path: Path, runner) -> tuple[ControlPlane, ApprovalService]:
    audit_db = tmp_path / "audit.db"
    cp_home = tmp_path / "cp-home"
    cp_home.mkdir()
    secret = b"a" * 32
    approval = ApprovalService(secret=secret, db_path=audit_db)
    ops = OfficialHermesOps(hermes_bin="hermes", hermes_home=str(cp_home), runner=runner)
    plane = ControlPlane(ops=ops, audit_db=audit_db, approval_service=approval)
    return plane, approval


def test_apply_without_approval_still_fails_closed(tmp_path: Path) -> None:
    cp_home = tmp_path / "cp-home"
    cp_home.mkdir()
    plane = ControlPlane(ops=OfficialHermesOps(hermes_home=str(cp_home)), audit_db=tmp_path / "audit.db")
    preview = plane.preview("bot", {"bot_id": "shopping"})
    with pytest.raises(ControlPlaneError, match="approval_id is required"):
        plane.apply("bot", preview["plan_id"])


def test_apply_with_plain_string_approval_is_rejected(tmp_path: Path) -> None:
    plane, _ = _configured_plane(tmp_path, lambda *_: pytest.fail("must not run"))
    preview = plane.preview("bot", {"bot_id": "shopping"})
    with pytest.raises(ControlPlaneError, match="approval_id format is invalid"):
        plane.apply("bot", preview["plan_id"], approval_id="approval-1")


def test_apply_with_unconfigured_approval_service_is_staging_only(tmp_path: Path) -> None:
    cp_home = tmp_path / "cp-home"
    cp_home.mkdir()
    plane = ControlPlane(
        ops=OfficialHermesOps(hermes_home=str(cp_home), runner=lambda *_: pytest.fail("must not run")),
        audit_db=tmp_path / "audit.db",
    )
    preview = plane.preview("bot", {"bot_id": "shopping"})
    with pytest.raises(ControlPlaneError, match="approval service secret is not configured"):
        plane.apply("bot", preview["plan_id"], approval_id="oci-approve:xxx")


def test_apply_rejects_tampered_or_wrong_plan_approval(tmp_path: Path) -> None:
    plane, approval = _configured_plane(tmp_path, lambda *_: pytest.fail("must not run"))
    preview = plane.preview("bot", {"bot_id": "shopping"})
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")

    # Tampered token suffix
    with pytest.raises(ControlPlaneError, match="approval_id is malformed"):
        plane.apply("bot", preview["plan_id"], approval_id=token + "x")

    # Wrong plan
    other_preview = plane.preview("bot", {"bot_id": "other"})
    other_token = approval.issue(other_preview["plan_id"], other_preview["candidate_hash"], approver="ops-lead")
    with pytest.raises(ControlPlaneError, match="bound to a different plan"):
        plane.apply("bot", preview["plan_id"], approval_id=other_token)


def test_apply_rejects_expired_approval(tmp_path: Path) -> None:
    plane, approval = _configured_plane(tmp_path, lambda *_: pytest.fail("must not run"))
    preview = plane.preview("bot", {"bot_id": "shopping"})
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead", ttl_seconds=-1)
    with pytest.raises(ControlPlaneError, match="approval_id has expired"):
        plane.apply("bot", preview["plan_id"], approval_id=token)


def test_apply_rejects_reused_approval(tmp_path: Path) -> None:
    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    plane, approval = _configured_plane(tmp_path, runner)
    preview_a = plane.preview("bot", {"bot_id": "shopping"})
    token = approval.issue(preview_a["plan_id"], preview_a["candidate_hash"], approver="ops-lead")
    result = plane.apply("bot", preview_a["plan_id"], approval_id=token)
    assert result["status"] == "applied"
    # Returned approval_id is the nonce, not the signed bearer token.
    assert result["approval_id"] != token

    # Reusing the same token on a different plan fails because the token is
    # bound to plan_a; consuming it again also fails inside ApprovalService.
    preview_b = plane.preview("bot", {"bot_id": "other"})
    with pytest.raises(ControlPlaneError, match="bound to a different plan|already been used"):
        plane.apply("bot", preview_b["plan_id"], approval_id=token)


def test_apply_writes_audit_record(tmp_path: Path) -> None:
    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout="created shopping\n", stderr="")

    plane, approval = _configured_plane(tmp_path, runner)
    preview = plane.preview("bot", {"bot_id": "shopping", "display_name": "Shopping bot"})
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result = plane.apply("bot", preview["plan_id"], approval_id=token)

    assert result["status"] == "applied"
    assert result["verification"]["verified"] is False
    assert result["verification"]["reason"] == "no_runtime_verifier_configured"
    # Returned approval_id is the nonce, not the signed bearer token.
    assert result["approval_id"] != token

    with __import__("sqlite3").connect(plane.audit_db) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute("SELECT * FROM control_plane_audit").fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert row["plan_id"] == preview["plan_id"]
    assert row["operation"] == "bot"
    assert row["status"] == "applied"
    # Audit stores a hash of the signed token, not the token itself.
    assert row["approval_id"].startswith("sha256:")
    assert row["approval_id"] != token
    assert row["verified"] == 0
    assert row["verification_reason"] == "no_runtime_verifier_configured"
    assert row["approver"] == "ops-lead"
    assert "hermes" in row["argv"]


def test_apply_unsupported_writes_audit_record_with_verified_false(tmp_path: Path) -> None:
    plane, approval = _configured_plane(tmp_path, lambda *_: pytest.fail("must not run"))
    preview = plane.preview(
        "channel",
        {"profile_id": "mail", "action": "create", "guild_id": "g", "channel_id": "c"},
    )
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result = plane.apply("channel", preview["plan_id"], approval_id=token)

    assert result["status"] == "unsupported_official_op"
    assert result["verification"]["verified"] is False

    with __import__("sqlite3").connect(plane.audit_db) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute("SELECT * FROM control_plane_audit").fetchall()
    assert len(rows) == 1
    assert rows[0]["operation"] == "channel"
    assert rows[0]["status"] == "unsupported_official_op"
    assert rows[0]["verified"] == 0


def test_custom_verifier_result_is_returned(tmp_path: Path) -> None:
    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    def verifier(operation: str, candidate: Mapping[str, Any], official: Mapping[str, Any]) -> dict[str, Any]:
        return {"verified": False, "reason": "runtime_state_not_checked", "method": "custom"}

    plane, approval = _configured_plane(
        tmp_path,
        runner,
    )
    plane._ops = OfficialHermesOps(hermes_bin="hermes", hermes_home=plane._ops.hermes_home, runner=runner, verifier=verifier)
    preview = plane.preview("bot", {"bot_id": "shopping"})
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result = plane.apply("bot", preview["plan_id"], approval_id=token)

    assert result["verification"]["verified"] is False
    assert result["verification"]["method"] == "custom"

    with __import__("sqlite3").connect(plane.audit_db) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute("SELECT * FROM control_plane_audit").fetchall()
    assert rows[0]["verification_reason"] == "runtime_state_not_checked"


def test_cli_env_does_not_inherit_gateway_secrets_or_home_path(tmp_path: Path) -> None:
    from runtime.official_ops import build_cli_env

    home = tmp_path / "hermes-home"
    home.mkdir()
    source = {
        "PATH": "/malicious:/usr/bin:/bin",
        "HOME": "/tmp/attacker-home",
        "LANG": "C.UTF-8",
        "HERMES_TIMEZONE": "Asia/Tokyo",
        "HERMES_HOME": "/tmp/attacker-hermes-home",
        "DISCORD_BOT_TOKEN": "secret-discord",
        "DISCORD_GUILD_ID": "123",
        "GOOGLE_SERVICE_ACCOUNT_JSON": '{"type":"service_account"}',
        "GOOGLE_SERVICE_ACCOUNT_FILE": "/etc/hermes-secretary/google-service-account.json",
        "GOOGLE_CALENDAR_ID": "primary",
        "MAIL_OWNER_ID": "owner",
        "HERMES_OPENCODEX_KEY": "opencodex-secret",
        "CURSOR_API_KEY_FILE": "/etc/hermes-secrets/cursor-api.key",
        "CONTROL_PLANE_APPROVAL_SECRET": "approval-secret",
        "HERMES_CURSOR_DIRECT_KEY_FILE": "/etc/hermes-secrets/cursor-direct.key",
    }
    env = build_cli_env(
        source,
        hermes_home=str(home),
        hermes_bin="/opt/hermes/venv/bin/hermes",
    )
    assert env["HERMES_HOME"] == str(home.resolve())
    assert env["HOME"] == str(home.resolve())
    assert env["HERMES_TIMEZONE"] == "Asia/Tokyo"
    # PATH must not inherit the malicious prefix.
    assert env["PATH"].startswith("/opt/hermes/venv/bin")
    assert "/malicious" not in env["PATH"]
    assert "/tmp/attacker-home" not in env.values()
    leaked = [
        "DISCORD_BOT_TOKEN",
        "DISCORD_GUILD_ID",
        "GOOGLE_SERVICE_ACCOUNT_JSON",
        "GOOGLE_SERVICE_ACCOUNT_FILE",
        "GOOGLE_CALENDAR_ID",
        "MAIL_OWNER_ID",
        "HERMES_OPENCODEX_KEY",
        "CURSOR_API_KEY_FILE",
        "CONTROL_PLANE_APPROVAL_SECRET",
        "HERMES_CURSOR_DIRECT_KEY_FILE",
    ]
    for key in leaked:
        assert key not in env
    assert "/tmp/attacker-hermes-home" not in env.values()
    assert "secret-discord" not in env.values()
    assert "opencodex-secret" not in env.values()
    assert "approval-secret" not in env.values()


def test_relative_hermes_home_is_rejected() -> None:
    from runtime.official_ops import pin_hermes_home

    with pytest.raises(OfficialOpError, match="absolute"):
        pin_hermes_home("relative/home")


def test_control_plane_hermes_home_is_required() -> None:
    from runtime.official_ops import pin_hermes_home

    with pytest.raises(OfficialOpError, match="CONTROL_PLANE_HERMES_HOME"):
        pin_hermes_home()


def test_control_plane_hermes_home_rejects_gateway_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from runtime.official_ops import pin_hermes_home

    gateway = tmp_path / "gateway-home"
    gateway.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(gateway))
    monkeypatch.setenv("CONTROL_PLANE_HERMES_HOME", str(gateway))
    with pytest.raises(OfficialOpError, match="gateway HERMES_HOME"):
        pin_hermes_home()


def test_control_plane_hermes_home_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from runtime.official_ops import OfficialHermesOps, OfficialOpError

    pinned = tmp_path / "control-plane-home"
    pinned.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "gateway-home"))
    ops = OfficialHermesOps(hermes_bin="hermes", hermes_home=str(pinned))
    assert ops.hermes_home == str(pinned.resolve())

    # Environment values must stay on the canonical path that matches the
    # systemd ReadWritePaths; only an explicit constructor override may differ.
    monkeypatch.setenv("CONTROL_PLANE_HERMES_HOME", str(pinned))
    with pytest.raises(OfficialOpError):
        OfficialHermesOps(hermes_bin="hermes")


def test_run_cli_uses_deterministic_home_path_and_no_parent_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "hermes-home"
    home.mkdir()
    captured: dict[str, object] = {}

    def fake_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured["args"] = args
        captured["kwargs"] = kwargs
        argv = kwargs.get("args") if "args" in kwargs else args[0]
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")  # type: ignore[arg-type]

    monkeypatch.setattr("runtime.official_ops.subprocess.run", fake_run)
    monkeypatch.setenv("PATH", "/malicious:/usr/bin:/bin")
    monkeypatch.setenv("HOME", "/tmp/attacker-home")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "leaked-token")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", '{"private_key":"x"}')
    monkeypatch.setenv("HERMES_OPENCODEX_KEY", "leaked-opencodex")
    monkeypatch.setenv("CONTROL_PLANE_APPROVAL_SECRET", "leaked-approval")
    ops = OfficialHermesOps(
        hermes_bin="/opt/hermes/venv/bin/hermes",
        hermes_home=str(home),
    )
    completed = ops._run_cli(["/opt/hermes/venv/bin/hermes", "--version"], 5.0)
    assert completed.returncode == 0
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["shell"] is False
    env = kwargs["env"]
    assert isinstance(env, dict)
    assert env["HERMES_HOME"] == str(home.resolve())
    assert env["HOME"] == str(home.resolve())
    assert kwargs["cwd"] == str(home.resolve())
    assert env["PATH"].startswith("/opt/hermes/venv/bin")
    assert "/malicious" not in env["PATH"]
    assert "/tmp/attacker-home" not in env.values()
    for secret in (
        "DISCORD_BOT_TOKEN",
        "GOOGLE_SERVICE_ACCOUNT_JSON",
        "HERMES_OPENCODEX_KEY",
        "CONTROL_PLANE_APPROVAL_SECRET",
    ):
        assert secret not in env
        assert "leaked" not in "".join(env.values())


def test_plan_is_consumed_after_successful_apply(tmp_path: Path) -> None:
    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    plane, approval = _configured_plane(tmp_path, runner)
    preview = plane.preview("bot", {"bot_id": "shopping"})
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result = plane.apply("bot", preview["plan_id"], approval_id=token)
    assert result["status"] == "applied"

    # Re-applying the same plan is no longer valid, even with a fresh approval.
    fresh_token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    with pytest.raises(ControlPlaneError, match="preview plan is unavailable"):
        plane.apply("bot", preview["plan_id"], approval_id=fresh_token)


def test_verifier_failure_is_audited_as_verification_failed(tmp_path: Path) -> None:
    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    def failing_verifier(operation: str, candidate: Mapping[str, Any], official: Mapping[str, Any]) -> dict[str, Any]:
        raise RuntimeError("runtime probe unavailable")

    plane, approval = _configured_plane(tmp_path, runner)
    plane._ops = OfficialHermesOps(
        hermes_bin="hermes",
        hermes_home=plane._ops.hermes_home,
        runner=runner,
        verifier=failing_verifier,
    )
    preview = plane.preview("bot", {"bot_id": "shopping"})
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    with pytest.raises(ControlPlaneError, match="CLI succeeded but verification failed"):
        plane.apply("bot", preview["plan_id"], approval_id=token)

    with __import__("sqlite3").connect(plane.audit_db) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute("SELECT * FROM control_plane_audit WHERE status = 'verification_failed'").fetchall()
    assert len(rows) == 1
    assert rows[0]["operation"] == "bot"
    assert rows[0]["verified"] == 0
    assert "runtime probe unavailable" in rows[0]["error"]


def test_plan_is_consumed_after_runner_error(tmp_path: Path) -> None:
    plane, approval = _configured_plane(tmp_path, lambda *_: (_ for _ in ()).throw(subprocess.TimeoutExpired("hermes", 60)))
    preview = plane.preview("bot", {"bot_id": "shopping"})
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    with pytest.raises(ControlPlaneError, match="timed out"):
        plane.apply("bot", preview["plan_id"], approval_id=token)

    with __import__("sqlite3").connect(plane.audit_db) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute("SELECT * FROM control_plane_audit WHERE status = 'failed'").fetchall()
    assert len(rows) == 1
    assert rows[0]["operation"] == "bot"
    # The constructed argv is recorded even when the runner fails.
    assert "hermes" in rows[0]["argv"]

    # The plan is consumed, so retry is not allowed.
    fresh_token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    with pytest.raises(ControlPlaneError, match="preview plan is unavailable"):
        plane.apply("bot", preview["plan_id"], approval_id=fresh_token)


def test_plan_is_restored_after_unsupported_apply(tmp_path: Path) -> None:
    plane, approval = _configured_plane(tmp_path, lambda *_: pytest.fail("must not run"))
    preview = plane.preview(
        "channel",
        {"profile_id": "mail", "action": "create", "guild_id": "g", "channel_id": "c"},
    )
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result = plane.apply("channel", preview["plan_id"], approval_id=token)
    assert result["status"] == "unsupported_official_op"

    # Unsupported apply has no side effects; the plan can be re-applied.
    fresh_token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result2 = plane.apply("channel", preview["plan_id"], approval_id=fresh_token)
    assert result2["status"] == "unsupported_official_op"


def test_malformed_approval_payload_is_rejected(tmp_path: Path) -> None:
    import base64

    plane, _ = _configured_plane(tmp_path, lambda *_: pytest.fail("must not run"))
    preview = plane.preview("bot", {"bot_id": "shopping"})
    with pytest.raises(ControlPlaneError, match="approval_id is malformed"):
        plane.apply("bot", preview["plan_id"], approval_id="oci-approve:bm90LWEtZGljdA")

    # Valid base64 JSON but not a dict -> must fail closed, not AttributeError.
    list_token = "oci-approve:" + base64.urlsafe_b64encode(b"[]").decode("ascii").rstrip("=")
    with pytest.raises(ControlPlaneError, match="approval_id payload is malformed"):
        plane.apply("bot", preview["plan_id"], approval_id=list_token)


def test_hermes_home_must_exist_for_run_cli(tmp_path: Path) -> None:
    from runtime.official_ops import OfficialHermesOps

    missing = tmp_path / "missing-home"
    ops = OfficialHermesOps(hermes_bin="hermes", hermes_home=str(missing))
    with pytest.raises(OfficialOpError, match="does not exist"):
        ops._run_cli(["hermes", "--version"], 5.0)
