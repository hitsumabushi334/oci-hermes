"""Real host observation for secretary_ops (no env-var fakes, no shell)."""

from __future__ import annotations

import json

from runtime.ops_observer import HostObserver
from tests.test_secretary_ops import Context, _load


def _proc(tmp_path):
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "loadavg").write_text("0.50 0.40 0.30 1/200 12345\n", encoding="utf-8")
    (proc / "meminfo").write_text(
        "MemTotal:       24576000 kB\nMemFree:  1000 kB\nMemAvailable:   12288000 kB\n",
        encoding="utf-8",
    )
    return proc


def _observer(tmp_path, **overrides):
    home = tmp_path / "hermes"
    (home / "logs").mkdir(parents=True)
    kwargs = {
        "hermes_home": home,
        "proc_root": _proc(tmp_path),
        "gateway_status": lambda: {"state": "running"},
    }
    kwargs.update(overrides)
    return HostObserver(**kwargs), home


def test_metrics_read_proc_and_disk_usage(tmp_path) -> None:
    observer, _ = _observer(tmp_path)
    result = observer("metrics", {})
    assert result["success"] is True
    metrics = result["metrics"]
    assert metrics["load_1m"] == 0.5
    assert metrics["memory_total_bytes"] == 24576000 * 1024
    assert metrics["memory_available_bytes"] == 12288000 * 1024
    assert metrics["disk_total_bytes"] > 0
    assert 0 <= metrics["disk_used_ratio"] <= 1


def test_metrics_name_filter_is_applied(tmp_path) -> None:
    observer, _ = _observer(tmp_path)
    result = observer("metrics", {"names": ["load_1m", "not_a_metric"]})
    assert result["metrics"] == {"load_1m": 0.5}


def test_metrics_without_proc_still_reports_disk(tmp_path) -> None:
    observer, _ = _observer(tmp_path, proc_root=tmp_path / "missing")
    result = observer("metrics", {})
    assert result["success"] is True
    assert "load_1m" not in result["metrics"]
    assert "disk_total_bytes" in result["metrics"]


def test_logs_tail_fixed_gateway_log_bounded(tmp_path) -> None:
    observer, home = _observer(tmp_path)
    lines = [f"line {index}" for index in range(300)]
    (home / "logs" / "gateway.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    result = observer("logs", {"limit": 5})
    assert result["success"] is True
    assert result["entries"] == [f"line {index}" for index in range(295, 300)]
    assert observer("logs", {"limit": 1000})["entries"].__len__() == 100


def test_logs_read_only_a_bounded_tail_window(monkeypatch, tmp_path) -> None:
    import runtime.ops_observer as ops_observer

    monkeypatch.setattr(ops_observer, "LOG_TAIL_MAX_BYTES", 64)
    observer, home = _observer(tmp_path)
    huge_head = "x" * 10_000
    tail = [f"line {index}" for index in range(3)]
    (home / "logs" / "gateway.log").write_text(
        huge_head + "\n" + "\n".join(tail) + "\n", encoding="utf-8"
    )
    result = observer("logs", {"limit": 50})
    # Only the window is read, and its partial first line is dropped.
    assert result["entries"] == tail


def test_ops_manifest_declares_every_registered_tool(monkeypatch) -> None:
    from pathlib import Path

    import yaml

    plugin = _load(monkeypatch)
    context = Context()
    plugin.register(context)
    manifest = yaml.safe_load(
        (Path(__file__).parents[1] / "plugins" / "secretary_ops" / "plugin.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert set(manifest["provides_tools"]) == set(context.entries)


def test_logs_missing_file_is_unknown_not_success(tmp_path) -> None:
    observer, _ = _observer(tmp_path)
    result = observer("logs", {})
    assert result == {"success": False, "status": "unknown", "entries": []}


def test_health_maps_gateway_state_and_never_guesses_healthy(tmp_path) -> None:
    running, _ = _observer(tmp_path / "a", gateway_status=lambda: {"state": "running"})
    assert running("health", {}) == {"success": True, "status": "healthy", "gateway": "running"}
    stopped, _ = _observer(tmp_path / "b", gateway_status=lambda: {"state": "stopped"})
    assert stopped("health", {})["status"] == "unhealthy"

    def broken():
        raise OSError("no status")

    unknown, _ = _observer(tmp_path / "c", gateway_status=broken)
    assert unknown("health", {}) == {"success": False, "status": "unknown"}


def test_plugin_default_observation_has_no_env_fakes(monkeypatch, tmp_path) -> None:
    plugin = _load(monkeypatch)
    monkeypatch.setenv("OPS_HEALTH_STATUS", "healthy")
    observer, _ = _observer(tmp_path, gateway_status=lambda: {"state": "stopped"})
    monkeypatch.setattr(plugin, "_default_observer", lambda: observer)
    context = Context()
    plugin.register(context)
    result = json.loads(context.entries["ops_health"]["handler"]({}))
    assert result["status"] == "unhealthy"


def test_logs_are_redacted_through_plugin(monkeypatch, tmp_path) -> None:
    plugin = _load(monkeypatch)
    observer, home = _observer(tmp_path)
    (home / "logs" / "gateway.log").write_text("token=abc123 ok\n", encoding="utf-8")
    monkeypatch.setattr(plugin, "_default_observer", lambda: observer)
    context = Context()
    plugin.register(context)
    result = json.loads(context.entries["ops_logs"]["handler"]({"limit": 1}))
    assert result["entries"] == ["token=[REDACTED] ok"]


def test_logs_redact_bearer_and_token_formats(monkeypatch, tmp_path) -> None:
    plugin = _load(monkeypatch)
    observer, home = _observer(tmp_path)
    jwt = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
        "signaturepart0123456789abcdefghijklmnopqrstuvwxyz"
    )
    lines = [
        "Authorization: Bearer sk-abcdefghijklmnopqrstuvwxyz012345",
        "standalone ghp_abcdefghijklmnopqrstuvwxyz012345",
        f"jwt {jwt}",
        "clone https://user:ghp_abcdefghijklmnopqrstuvwxyz012345@github.com/org/repo.git",
        "xoxb-1234567890-abcdefghijklmnop",
    ]
    (home / "logs" / "gateway.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(plugin, "_default_observer", lambda: observer)
    context = Context()
    plugin.register(context)
    result = json.loads(context.entries["ops_logs"]["handler"]({"limit": 10}))
    blob = "\n".join(result["entries"])
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" not in blob
    assert "ghp_abcdefghijklmnopqrstuvwxyz012345" not in blob
    assert jwt not in blob
    assert "user:ghp_" not in blob
    assert "xoxb-1234567890-abcdefghijklmnop" not in blob
    assert blob.count("[REDACTED]") >= 4
    # Authorization: Bearer <cred> must not leave the credential after REDACTED.
    assert "Authorization: [REDACTED] sk-" not in blob
    assert "Authorization: Bearer [REDACTED]" in blob or "Authorization: [REDACTED]" in blob


def test_hermes_gateway_status_parses_fixed_cli_output() -> None:
    from runtime.ops_observer import GATEWAY_STATUS_ARGV, hermes_gateway_status

    calls = []

    def run(argv):
        calls.append(list(argv))
        return 0, "✓ Gateway is running (pid 42)\n"

    assert hermes_gateway_status(run=run) == {"state": "running"}
    assert calls == [GATEWAY_STATUS_ARGV]
    assert GATEWAY_STATUS_ARGV[1:] == ["gateway", "status"]
    assert hermes_gateway_status(run=lambda argv: (1, "✗ Gateway is not running\n")) == {
        "state": "stopped"
    }
    assert hermes_gateway_status(run=lambda argv: (0, "weird output")) == {"state": "unknown"}


def test_gateway_restart_runbook_describes_the_approval_path(monkeypatch) -> None:
    plugin = _load(monkeypatch)
    context = Context()
    plugin.register(context)
    result = json.loads(context.entries["ops_runbook"]["handler"]({"name": "gateway_restart"}))
    assert result["success"] is True
    assert result["status"] == "completed"
    assert result["steps"] == [
        "ops_restart_request",
        "bot_admin control-plane preview_gateway with returned candidate; verify plan_id + plan_hash",
        "bot_admin approval + control-plane apply_gateway",
        "ops_restart_status",
        "ops_health",
    ]
    assert "unimplemented" not in json.dumps(result)
