"""Contract for the live E2E runner scaffold (runs hermetically with a fake CLI)."""

from __future__ import annotations

import json
import os
import sys

import pytest

from tests import live_e2e_runner as runner
from tests.test_live_e2e_gate import LIVE_CASES


class FakeCli:
    def __init__(self, responses: dict[tuple[str, ...], tuple[int, str]]) -> None:
        self.responses = responses
        self.calls: list[tuple[list[str], dict[str, str]]] = []

    def __call__(self, argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        self.calls.append((list(argv), dict(env)))
        return self.responses.get(tuple(argv), (1, "unexpected"))


def test_every_gate_case_has_a_declared_mode() -> None:
    assert set(runner.CASES) == set(LIVE_CASES)
    for spec in runner.CASES.values():
        assert spec.mode in {"live", "manual"}
        assert isinstance(spec.side_effects, bool)


def test_manual_cases_are_reported_as_skipped_not_passed(tmp_path, monkeypatch) -> None:
    report = tmp_path / "report.jsonl"
    monkeypatch.setenv("HERMES_E2E_REPORT", str(report))
    result = runner.run_case("Calendar continuity", cli=FakeCli({}))
    assert result["mode"] == "skipped"
    assert result["status"] == "skipped"
    record = json.loads(report.read_text(encoding="utf-8").splitlines()[-1])
    assert record["case"] == "Calendar continuity"
    assert record["status"] == "skipped"


def test_side_effect_cases_need_explicit_opt_in(monkeypatch) -> None:
    monkeypatch.delenv("HERMES_E2E_ALLOW_SIDE_EFFECTS", raising=False)
    cli = FakeCli({})
    result = runner.run_case("restart recovery", cli=cli)
    assert result["status"] == "skipped"
    assert cli.calls == []


def test_live_case_passes_only_on_verified_cli_state(monkeypatch) -> None:
    cli = FakeCli({tuple(runner.GATEWAY_STATUS_ARGV): (0, "Gateway: running\n")})
    result = runner.run_case("Ops", cli=cli)
    assert result == {
        "case": "Ops",
        "mode": "live",
        "status": "pass",
        "detail": "gateway running",
    }
    failing = FakeCli({tuple(runner.GATEWAY_STATUS_ARGV): (0, "Gateway: stopped\n")})
    assert runner.run_case("Ops", cli=failing)["status"] == "fail"


def test_profiles_listed_helper_requires_every_canonical_profile(monkeypatch) -> None:
    # Profile isolation itself is manual (E2E-ISO-01); keep testing the helper.
    monkeypatch.setattr(runner, "list_profile_ids", lambda: ["general", "calendar"])
    ok = FakeCli({tuple(runner.PROFILE_LIST_ARGV): (0, "general\ncalendar\n")})
    assert runner._profiles_listed(ok, {}) == (True, "all canonical profiles listed")
    missing = FakeCli({tuple(runner.PROFILE_LIST_ARGV): (0, "general\n")})
    result_ok, detail = runner._profiles_listed(missing, {})
    assert result_ok is False
    assert "calendar" in detail


def test_inventory_only_cases_are_manual() -> None:
    for name in (
        "Bot/Profile isolation",
        "Cron continuity",
        "Profile isolation",
        "Cron/Briefing",
    ):
        assert runner.CASES[name].mode == "manual", name


def test_restart_case_uses_the_supervising_systemd_unit(monkeypatch) -> None:
    monkeypatch.setenv("HERMES_E2E_ALLOW_SIDE_EFFECTS", "1")
    monkeypatch.setattr(runner.time, "sleep", lambda _s: None)
    cli = FakeCli(
        {
            tuple(runner.GATEWAY_RESTART_ARGV): (0, ""),
            tuple(runner.GATEWAY_STATUS_ARGV): (0, "✓ Gateway is running (PID: 1)\n"),
        }
    )
    assert runner.run_case("restart recovery", cli=cli)["status"] == "pass"
    # Never `hermes gateway restart`: it could spawn a second Discord gateway.
    assert runner.GATEWAY_RESTART_ARGV == [
        "systemctl", "restart", "hermes-secretary-minimal.service"
    ]


def test_secrets_come_from_file_into_child_env_only(tmp_path, monkeypatch) -> None:
    secrets = tmp_path / "e2e.env"
    secrets.write_text("DISCORD_E2E_TOKEN=super-secret-value\n# comment\n", encoding="utf-8")
    if os.name != "nt":
        secrets.chmod(0o600)
    report = tmp_path / "report.jsonl"
    monkeypatch.setenv("HERMES_E2E_SECRETS_FILE", str(secrets))
    monkeypatch.setenv("HERMES_E2E_REPORT", str(report))
    cli = FakeCli({tuple(runner.GATEWAY_STATUS_ARGV): (0, "Gateway: running\n")})
    runner.run_case("Ops", cli=cli)
    argv, env = cli.calls[0]
    assert env["DISCORD_E2E_TOKEN"] == "super-secret-value"
    assert "super-secret-value" not in " ".join(argv)
    assert "super-secret-value" not in report.read_text(encoding="utf-8")
    assert "DISCORD_E2E_TOKEN" not in os.environ


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_world_readable_secrets_file_is_rejected(tmp_path, monkeypatch) -> None:
    secrets = tmp_path / "e2e.env"
    secrets.write_text("A=b\n", encoding="utf-8")
    secrets.chmod(0o644)
    monkeypatch.setenv("HERMES_E2E_SECRETS_FILE", str(secrets))
    with pytest.raises(PermissionError):
        runner.run_case("Ops", cli=FakeCli({}))


def test_cli_output_is_not_copied_into_the_report(tmp_path, monkeypatch) -> None:
    report = tmp_path / "report.jsonl"
    monkeypatch.setenv("HERMES_E2E_REPORT", str(report))
    cli = FakeCli({tuple(runner.GATEWAY_STATUS_ARGV): (0, "Gateway: running token=abc\n")})
    runner.run_case("Ops", cli=cli)
    assert "token=abc" not in report.read_text(encoding="utf-8")
