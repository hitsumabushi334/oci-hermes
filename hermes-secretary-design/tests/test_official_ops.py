from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
import yaml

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


def test_profile_use_is_not_exposed_because_it_changes_the_sticky_default() -> None:
    with pytest.raises(OfficialOpError, match="unsupported profile action"):
        argv_for("profile", {"profile_id": "shopping", "action": "use"}, hermes_bin="hermes")


def test_profile_disable_and_enable_park_and_unpark_in_the_multiplex_gateway() -> None:
    disable = argv_for("profile", {"profile_id": "librarian", "action": "disable"}, hermes_bin="hermes")
    enable = argv_for("profile", {"profile_id": "librarian", "action": "enable"}, hermes_bin="hermes")
    assert disable == ["hermes", "-p", "librarian", "gateway", "stop"]
    assert enable == ["hermes", "-p", "librarian", "gateway", "start"]
    for argv in (disable, enable):
        assert "--all" not in argv and "--force" not in argv


def test_default_profile_lifecycle_is_never_addressed() -> None:
    with pytest.raises(OfficialOpError, match="default"):
        argv_for("profile", {"profile_id": "default", "action": "disable"}, hermes_bin="hermes")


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


def test_profile_patch_action_is_rejected() -> None:
    with pytest.raises(OfficialOpError, match="unsupported profile action"):
        argv_for(
            "profile",
            {"profile_id": "shopping", "action": "patch", "patch": {"display_name": "Updated bot"}},
            hermes_bin="hermes",
        )


def test_profile_update_sets_only_allowlisted_config_keys() -> None:
    argv = argv_for(
        "profile",
        {"profile_id": "librarian", "action": "update", "key": "display.personality", "value": "concise"},
        hermes_bin="hermes",
    )
    assert argv == ["hermes", "-p", "librarian", "config", "set", "display.personality", "concise"]
    turns = argv_for(
        "profile",
        {"profile_id": "librarian", "action": "update", "key": "agent.max_turns", "value": 40},
        hermes_bin="hermes",
    )
    assert turns[-2:] == ["agent.max_turns", "40"]
    for key, value in (("terminal.backend", "local"), ("model.default", "x"), ("display.personality", "a b")):
        with pytest.raises(OfficialOpError):
            argv_for(
                "profile",
                {"profile_id": "librarian", "action": "update", "key": key, "value": value},
                hermes_bin="hermes",
            )


def test_model_clear_unsets_the_profile_default() -> None:
    argv = argv_for("model", {"profile_id": "librarian", "action": "clear"}, hermes_bin="hermes")
    assert argv == ["hermes", "-p", "librarian", "config", "unset", "model.default"]


def test_channel_operation_no_longer_exists() -> None:
    with pytest.raises(OfficialOpError, match="not allowlisted"):
        argv_for("channel", {"profile_id": "mail", "action": "create"}, hermes_bin="hermes")


def test_tool_maps_to_pinned_hermes_plugin_cli() -> None:
    install = argv_for(
        "tool",
        {
            "profile_id": "researcher",
            "plugin": "chrome_profiles",
            "action": "install",
            "identifier": "anpicasso/hermes-plugin-chrome-profiles",
            "ref": PIN,
        },
        hermes_bin="hermes",
    )
    assert install == [
        "hermes", "-p", "researcher", "plugins", "install",
        "anpicasso/hermes-plugin-chrome-profiles", "--ref", PIN, "--no-deps", "--no-enable",
    ]
    base = {"profile_id": "researcher", "plugin": "chrome_profiles"}
    assert argv_for("tool", {**base, "action": "enable"}, hermes_bin="hermes") == [
        "hermes", "-p", "researcher", "plugins", "enable", "chrome_profiles", "--no-allow-tool-override",
    ]
    assert argv_for("tool", {**base, "action": "disable"}, hermes_bin="hermes")[-2:] == ["disable", "chrome_profiles"]
    assert argv_for("tool", {**base, "action": "remove"}, hermes_bin="hermes")[-2:] == ["remove", "chrome_profiles"]


@pytest.mark.parametrize("ref", ["main", "v1.0", "A" * 40, "a" * 39, None])
def test_tool_install_rejects_unpinned_refs(ref) -> None:
    with pytest.raises(OfficialOpError, match="40-character"):
        argv_for(
            "tool",
            {
                "profile_id": "researcher",
                "plugin": "chrome_profiles",
                "action": "install",
                "identifier": "anpicasso/hermes-plugin-chrome-profiles",
                "ref": ref,
            },
            hermes_bin="hermes",
        )


def test_gateway_restart_profile_and_screen_argv() -> None:
    assert argv_for("gateway", {"action": "restart_profile", "profile_id": "librarian"}, hermes_bin="hermes") == [
        "hermes", "-p", "librarian", "gateway", "restart",
    ]
    with pytest.raises(OfficialOpError, match="privileged registry applier"):
        argv_for("gateway", {"action": "restart_service"}, hermes_bin="hermes")
    screen = {"profile_id": "researcher"}
    assert argv_for("screen", {**screen, "action": "start"}, hermes_bin="hermes") == [
        "hermes", "-p", "researcher", "computer-use", "screen", "start",
    ]
    assert argv_for("screen", {**screen, "action": "stop"}, hermes_bin="hermes")[-1] == "stop"
    assert argv_for("screen", {**screen, "action": "status"}, hermes_bin="hermes")[-2:] == ["status", "--json"]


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
    # create is followed by a read-only `profile list` post-apply verification.
    assert calls == [
        ["hermes", "profile", "create", "shopping", "--description", "Shopping bot"],
        ["hermes", "profile", "list"],
    ]


def test_channel_preview_is_not_allowlisted(tmp_path: Path) -> None:
    plane, _ = _configured_plane(tmp_path, lambda *_: pytest.fail("must not run"))
    with pytest.raises(ControlPlaneError, match="not allowlisted"):
        plane.preview("channel", {"profile_id": "mail", "action": "create"})


def test_apply_profile_patch_is_rejected_at_preview(tmp_path: Path) -> None:
    plane, _ = _configured_plane(tmp_path, lambda *_: pytest.fail("must not run"))
    with pytest.raises(ControlPlaneError, match="unsupported profile action"):
        plane.preview(
            "profile",
            {"profile_id": "librarian", "action": "patch", "patch": {"display_name": "Renamed"}},
        )


PIN = "03d24e95e7b14125c5227797a3a6682c3d890c84"
ROOT = Path(__file__).parents[1]


def _policy_root(tmp_path: Path) -> Path:
    root = tmp_path / "policy-root"
    (root / "policy").mkdir(parents=True, exist_ok=True)
    (root / "config").mkdir(exist_ok=True)
    shutil.copy(ROOT / "policy" / "profiles.yml", root / "policy" / "profiles.yml")
    shutil.copy(ROOT / "config" / "bot_desktop.yml", root / "config" / "bot_desktop.yml")
    (root / "policy" / "plugins.yml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "plugins": {
                    "chrome_profiles": {
                        "identifier": "anpicasso/hermes-plugin-chrome-profiles",
                        "ref": PIN,
                    },
                    "floating": {"identifier": "owner/floating", "ref": "main"},
                },
            }
        ),
        encoding="utf-8",
    )
    return root


class FakeHermes:
    """Fake Hermes CLI keyed by the argv after the binary."""

    def __init__(self, responses: dict[str, tuple[int, str, str]] | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        rc, out, err = self.responses.get(" ".join(argv[1:]), (0, "ok", ""))
        return subprocess.CompletedProcess(argv, rc, stdout=out, stderr=err)


def _configured_plane(
    tmp_path: Path, runner, *, runtime_home: Path | None = None
) -> tuple[ControlPlane, ApprovalService]:
    audit_db = tmp_path / "audit.db"
    cp_home = tmp_path / "cp-home"
    cp_home.mkdir(exist_ok=True)
    secret = b"a" * 32
    approval = ApprovalService(secret=secret, db_path=audit_db)
    ops = OfficialHermesOps(
        hermes_bin="hermes",
        hermes_home=str(cp_home),
        runtime_home=str(runtime_home) if runtime_home else None,
        runner=runner,
    )
    plane = ControlPlane(
        ops=ops,
        audit_db=audit_db,
        approval_service=approval,
        registry_root=_policy_root(tmp_path),
        registry_spool=tmp_path / "spool",
    )
    return plane, approval


def _apply(plane: ControlPlane, approval: ApprovalService, operation: str, candidate: dict) -> dict:
    preview = plane.preview(operation, candidate)
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    return plane.apply(operation, preview["plan_id"], approval_id=token)


@pytest.mark.parametrize(
    ("operation", "candidate", "message"),
    [
        ("profile", {"profile_id": "bot_admin", "action": "disable"}, "protected"),
        ("profile", {"profile_id": "general", "action": "delete"}, "protected"),
        ("profile", {"profile_id": "ops", "action": "disable"}, "protected"),
        ("profile", {"profile_id": "ghost", "action": "enable"}, "policy/profiles.yml"),
        ("profile", {"profile_id": "default", "action": "enable"}, "default"),
        ("profile", {"profile_id": "default", "action": "delete"}, "default"),
        ("profile", {"profile_id": "librarian", "action": "use"}, "unsupported profile action"),
        ("model", {"profile_id": "ghost", "model": "gpt-5"}, "policy/profiles.yml"),
        ("cron", {"name": "x", "action": "pause", "target_profile": "ghost"}, "policy/profiles.yml"),
        ("screen", {"profile_id": "mail", "action": "start"}, "bot_desktop"),
        ("tool", {"profile_id": "researcher", "plugin": "unknown", "action": "install"}, "allowlist"),
        ("tool", {"profile_id": "researcher", "plugin": "floating", "action": "install"}, "pinned"),
        (
            "tool",
            {"profile_id": "researcher", "plugin": "chrome_profiles", "action": "install", "ref": "f" * 40},
            "allowlist",
        ),
        ("gateway", {"action": "restart_profile", "profile_id": "bot_admin"}, "bot_admin"),
        ("gateway", {"action": "restart_service", "reason": "x", "unit": "sshd.service"}, "allowlist"),
    ],
)
def test_preview_rejects_targets_outside_policy(tmp_path: Path, operation: str, candidate: dict, message: str) -> None:
    plane, _ = _configured_plane(tmp_path, lambda *_: pytest.fail("must not run"))
    with pytest.raises(ControlPlaneError, match=message):
        plane.preview(operation, candidate)


def test_preview_allows_orphan_profile_delete(tmp_path: Path) -> None:
    """Non-protected ids absent from policy/profiles.yml may be deleted (Hermes checks existence)."""
    plane, _ = _configured_plane(tmp_path, lambda *_: pytest.fail("must not run"))
    preview = plane.preview("profile", {"profile_id": "ghost", "action": "delete"})
    assert preview["success"] is True
    assert preview["status"] == "preview"
    assert preview["operation"] == "profile"
    assert preview["plan_id"].startswith("plan_")


def test_tool_install_preview_binds_the_allowlisted_pin_into_the_plan(tmp_path: Path) -> None:
    hermes = FakeHermes(
        {
            "-p researcher plugins list --json": (
                0,
                json.dumps([{"name": "chrome_profiles", "status": "not enabled"}]),
                "",
            )
        }
    )
    plane, approval = _configured_plane(tmp_path, hermes)
    preview = plane.preview("tool", {"profile_id": "researcher", "plugin": "chrome_profiles", "action": "install"})
    stored = plane.plans[preview["plan_id"]]["candidate"]
    assert stored["identifier"] == "anpicasso/hermes-plugin-chrome-profiles"
    assert stored["ref"] == PIN
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result = plane.apply("tool", preview["plan_id"], approval_id=token)
    assert result["status"] == "applied"
    assert PIN in hermes.calls[0]
    assert result["verification"] == {
        "verified": True,
        "reason": "plugin_installed_not_enabled",
        "method": "cli:-p researcher plugins list --json",
    }


def test_tool_enable_reinstalls_the_allowlisted_pin_before_enabling(tmp_path: Path) -> None:
    # An installed plugin with the allowlisted name may come from another source
    # or revision; enabling must first replace it with the pinned install.
    hermes = FakeHermes()
    plane, approval = _configured_plane(tmp_path, hermes)
    candidate = {"profile_id": "researcher", "plugin": "chrome_profiles", "action": "enable"}
    preview = plane.preview("tool", candidate)
    stored = plane.plans[preview["plan_id"]]["candidate"]
    assert stored["identifier"] == "anpicasso/hermes-plugin-chrome-profiles"
    assert stored["ref"] == PIN
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    plane.apply("tool", preview["plan_id"], approval_id=token)
    assert hermes.calls[0] == [
        "hermes", "-p", "researcher", "plugins", "install",
        "anpicasso/hermes-plugin-chrome-profiles", "--ref", PIN, "--no-deps", "--no-enable", "--force",
    ]
    assert hermes.calls[1] == [
        "hermes", "-p", "researcher", "plugins", "enable", "chrome_profiles", "--no-allow-tool-override",
    ]


def test_tool_enable_rejects_a_foreign_identifier_or_ref(tmp_path: Path) -> None:
    plane, _approval = _configured_plane(tmp_path, FakeHermes())
    base = {"profile_id": "researcher", "plugin": "chrome_profiles", "action": "enable"}
    for override in ({"identifier": "evil/fork"}, {"ref": "f" * 40}):
        with pytest.raises(ControlPlaneError, match="allowlist"):
            plane.preview("tool", {**base, **override})


def test_tool_enable_is_not_run_when_the_pinned_reinstall_fails(tmp_path: Path) -> None:
    install = (
        "-p researcher plugins install anpicasso/hermes-plugin-chrome-profiles "
        f"--ref {PIN} --no-deps --no-enable --force"
    )
    hermes = FakeHermes({install: (1, "", "clone failed")})
    plane, approval = _configured_plane(tmp_path, hermes)
    result = _apply(plane, approval, "tool", {"profile_id": "researcher", "plugin": "chrome_profiles", "action": "enable"})
    assert result["official"]["status"] == "failed"
    assert all("enable" not in call for call in hermes.calls)


PROFILE_LIST = """
 Profile          Model                        Gateway      Alias        Distribution
 ────    ────    ────
 ◆default         gpt-5                        running      —            —
  Shopping bot (shopping) —                    stopped      shopping     —
"""

GATEWAY_LIST = (
    "Gateways:\n"
    "  ✓ default (current)        — PID 12\n"
    "  ✓ librarian                — served by the default multiplexer\n"
    "  ✗ mail                     — not running\n"
)

CRON_LIST = """
Scheduled Jobs (profile: researcher)

  abc123 [paused]
    Name:      daily-digest
    Schedule:  0 9 * * *

  def456 [active]
    Name:      weekly
"""


def test_profile_create_is_verified_by_profile_list(tmp_path: Path) -> None:
    hermes = FakeHermes({"profile list": (0, PROFILE_LIST, "")})
    plane, approval = _configured_plane(tmp_path, hermes)
    result = _apply(plane, approval, "bot", {"bot_id": "shopping", "display_name": "Shopping bot"})
    assert result["verification"]["verified"] is True
    assert result["verification"]["reason"] == "profile_listed"
    assert hermes.calls[-1] == ["hermes", "profile", "list"]


def test_unparseable_probe_output_is_not_verified(tmp_path: Path) -> None:
    plane, approval = _configured_plane(tmp_path, FakeHermes())
    result = _apply(plane, approval, "bot", {"bot_id": "shopping"})
    assert result["status"] == "applied"
    assert result["verification"]["verified"] is False
    assert result["verification"]["reason"] == "profile_list_unparseable"


def test_profile_listed_matches_only_the_profile_id_column() -> None:
    from runtime.official_ops import profile_listed

    table = (
        " Profile          Model                        Gateway      Alias        Distribution\n"
        " ────    ────    ────\n"
        " ◆default         gpt-5 (mail)                 running      —            —\n"
        "  mail helper (other) —                        stopped      other        —\n"
    )
    assert profile_listed(table, "mail") is False
    assert profile_listed(table, "other") is True
    assert profile_listed(table, "default") is True
    assert profile_listed(PROFILE_LIST, "shopping") is True
    assert profile_listed(PROFILE_LIST, "bot") is False


def test_profile_disable_is_verified_by_parked_status(tmp_path: Path) -> None:
    hermes = FakeHermes(
        {
            "-p librarian gateway stop": (0, "Profile 'librarian' parked; its bots and cron are stopped.", ""),
            "-p librarian gateway status": (0, "Profile 'librarian': parked (hermes -p librarian gateway start)", ""),
        }
    )
    plane, approval = _configured_plane(tmp_path, hermes)
    result = _apply(plane, approval, "profile", {"profile_id": "librarian", "action": "disable"})
    assert result["official"]["argv"] == ["hermes", "-p", "librarian", "gateway", "stop"]
    assert result["verification"]["verified"] is True
    assert result["verification"]["reason"] == "profile_parked"


def test_unconfirmed_host_park_is_not_verified(tmp_path: Path) -> None:
    hermes = FakeHermes(
        {
            "-p librarian gateway stop": (
                0,
                "Profile 'librarian' parked, but immediate stop was not confirmed: host control socket did not answer.",
                "",
            )
        }
    )
    plane, approval = _configured_plane(tmp_path, hermes)
    result = _apply(plane, approval, "profile", {"profile_id": "librarian", "action": "disable"})
    assert result["verification"] == {"verified": False, "reason": "host_not_confirmed", "method": "cli_output"}


def test_profile_enable_is_verified_by_gateway_list(tmp_path: Path) -> None:
    hermes = FakeHermes({"gateway list": (0, GATEWAY_LIST, "")})
    plane, approval = _configured_plane(tmp_path, hermes)
    result = _apply(plane, approval, "profile", {"profile_id": "librarian", "action": "enable"})
    assert result["verification"]["verified"] is True
    mail = _apply(plane, approval, "profile", {"profile_id": "mail", "action": "enable"})
    assert mail["verification"] == {
        "verified": False,
        "reason": "profile_not_running",
        "method": "cli:gateway list",
    }


def test_model_and_profile_update_are_verified_by_config_get(tmp_path: Path) -> None:
    hermes = FakeHermes(
        {
            "-p librarian config get model.default": (0, "gpt-5\n", ""),
            "-p librarian config get display.personality": (0, "terse\n", ""),
        }
    )
    plane, approval = _configured_plane(tmp_path, hermes)
    model = _apply(plane, approval, "model", {"profile_id": "librarian", "model": "gpt-5"})
    assert model["verification"]["verified"] is True
    update = _apply(
        plane,
        approval,
        "profile",
        {"profile_id": "librarian", "action": "update", "key": "display.personality", "value": "concise"},
    )
    assert update["verification"]["verified"] is False
    assert update["verification"]["reason"] == "config_value_mismatch"


@pytest.mark.parametrize("raw, verified, reason", [
    ("model:\n  provider: inherited\n", True, "config_key_unset"),
    ("{}\n", True, "config_key_unset"),
    ("", True, "config_key_unset"),
    ("model.default: gpt-5\n", False, "config_key_still_set"),
    ("model:\n  default: gpt-5\n", False, "config_key_still_set"),
    ("model:\n  default: null\n", False, "config_key_still_set"),
    ("model: [\n", False, "profile_config_unreadable"),
    ("model: legacy-value\n", False, "profile_config_unparseable"),
    (None, False, "profile_config_unreadable"),
])
def test_model_clear_verifies_raw_runtime_profile_config(
    tmp_path: Path, raw: str | None, verified: bool, reason: str
) -> None:
    runtime = tmp_path / "gateway-home"
    path = runtime / "profiles" / "librarian" / "config.yaml"
    path.parent.mkdir(parents=True)
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
    # Control-plane data must not be consulted for a live-profile mutation.
    cp = tmp_path / "cp"
    stale = cp / "profiles" / "librarian" / "config.yaml"
    stale.parent.mkdir(parents=True)
    stale.write_text("model:\n  default: stale\n", encoding="utf-8")
    calls = []

    def runner(argv, timeout):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="inherited-default", stderr="")

    ops = OfficialHermesOps(hermes_home=str(cp), runtime_home=str(runtime), runner=runner)
    candidate = {"profile_id": "librarian", "action": "clear"}
    applied = ops.execute("model", candidate)
    result = ops.verify("model", candidate, applied)
    assert result["verified"] is verified
    assert result["reason"] == reason
    assert len(calls) == 1, "resolved config get is not a valid unset probe"


def test_cron_create_is_verified_by_cron_list(tmp_path: Path) -> None:
    hermes = FakeHermes({"-p researcher cron list --all": (0, CRON_LIST, "")})
    plane, approval = _configured_plane(tmp_path, hermes)
    result = _apply(
        plane,
        approval,
        "cron",
        {
            "name": "daily-digest",
            "action": "create",
            "schedule": "0 9 * * *",
            "task": "summarise",
            "target_profile": "researcher",
        },
    )
    assert result["verification"]["verified"] is True
    assert result["verification"]["reason"] == "cron_paused"


def test_screen_start_returns_tunnel_guidance_and_is_verified(tmp_path: Path) -> None:
    hermes = FakeHermes(
        {
            "-p researcher computer-use screen status --json": (
                0,
                json.dumps({"running": True, "display": ":7", "lease": {"holder": "agent"}}),
                "",
            )
        }
    )
    plane, approval = _configured_plane(tmp_path, hermes)
    result = _apply(plane, approval, "screen", {"profile_id": "researcher", "action": "start"})
    assert "SSH" in result["official"]["guidance"]
    assert "Take over" in result["official"]["guidance"]
    assert result["verification"]["verified"] is True
    status = _apply(plane, approval, "screen", {"profile_id": "researcher", "action": "status"})
    assert status["official"]["screen"]["running"] is True


def test_nonzero_exit_is_a_failed_result_with_redacted_stderr(tmp_path: Path) -> None:
    hermes = FakeHermes(
        {"-p librarian gateway start": (78, "", "refused: token=abc123secret profile is not parked")}
    )
    plane, approval = _configured_plane(tmp_path, hermes)
    result = _apply(plane, approval, "profile", {"profile_id": "librarian", "action": "enable"})
    assert result["success"] is False
    assert result["status"] == "failed"
    assert result["exit_code"] == 78
    assert "abc123secret" not in result["stderr"]
    assert "[REDACTED]" in result["stderr"]
    assert result["verification"]["verified"] is False
    assert len(hermes.calls) == 1
    with sqlite3.connect(plane.audit_db) as conn:
        conn.row_factory = sqlite3.Row
        [row] = conn.execute("SELECT * FROM control_plane_audit").fetchall()
    assert row["status"] == "failed"
    assert "78" in row["error"]
    assert "abc123secret" not in row["error"]


def test_apply_runs_against_the_runtime_home(tmp_path: Path) -> None:
    runtime = tmp_path / "gateway-home"
    runtime.mkdir()
    plane, approval = _configured_plane(tmp_path, FakeHermes(), runtime_home=runtime)
    result = _apply(plane, approval, "profile", {"profile_id": "librarian", "action": "enable"})
    assert result["official"]["hermes_home"] == str(runtime.resolve())


def test_run_cli_can_target_the_runtime_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cp_home = tmp_path / "cp"
    cp_home.mkdir()
    runtime = tmp_path / "gateway-home"
    runtime.mkdir()
    captured: dict = {}

    def fake_run(argv, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    monkeypatch.setattr("runtime.official_ops.subprocess.run", fake_run)
    ops = OfficialHermesOps(hermes_bin="hermes", hermes_home=str(cp_home), runtime_home=str(runtime))
    ops.execute("profile", {"profile_id": "librarian", "action": "enable"})
    assert captured["env"]["HERMES_HOME"] == str(runtime.resolve())
    assert captured["env"]["HOME"] == str(cp_home.resolve())
    assert captured["cwd"] == str(cp_home.resolve())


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
    assert result["verification"]["reason"] == "profile_list_unparseable"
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
    assert row["verification_reason"] == "profile_list_unparseable"
    assert row["approver"] == "ops-lead"
    assert "hermes" in row["argv"]


def test_apply_unsupported_writes_audit_record_with_verified_false(tmp_path: Path) -> None:
    plane, approval = _configured_plane(tmp_path, lambda *_: pytest.fail("must not run"))
    preview = plane.preview("profile", {"profile_id": "shopping", "action": "clone"})
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result = plane.apply("profile", preview["plan_id"], approval_id=token)

    assert result["status"] == "unsupported_official_op"
    assert result["verification"]["verified"] is False

    with __import__("sqlite3").connect(plane.audit_db) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute("SELECT * FROM control_plane_audit").fetchall()
    assert len(rows) == 1
    assert rows[0]["operation"] == "profile"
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
    preview = plane.preview("profile", {"profile_id": "shopping", "action": "clone"})
    token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result = plane.apply("profile", preview["plan_id"], approval_id=token)
    assert result["status"] == "unsupported_official_op"

    # Unsupported apply has no side effects; the plan can be re-applied.
    fresh_token = approval.issue(preview["plan_id"], preview["candidate_hash"], approver="ops-lead")
    result2 = plane.apply("profile", preview["plan_id"], approval_id=fresh_token)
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


def test_shipped_plugins_yml_pins_real_chrome_profiles_ref() -> None:
    """Fail closed if policy/plugins.yml still carries a synthetic placeholder SHA."""
    doc = yaml.safe_load((ROOT / "policy" / "plugins.yml").read_text(encoding="utf-8"))
    ref = doc["plugins"]["chrome_profiles"]["ref"]
    assert ref == PIN
    assert ref != "0123456789abcdef0123456789abcdef01234567"
    assert len(ref) == 40 and all(c in "0123456789abcdef" for c in ref)
