from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_secretary_artifacts import (
    artifact_tools as artifact_tools_fixture,  # pyright: ignore[reportImplicitRelativeImport]
)

artifact_tools = artifact_tools_fixture


@pytest.fixture
def docker_run(artifact_tools, monkeypatch):
    plugin, _, call = artifact_tools
    control = []
    monkeypatch.setattr(plugin.shutil, "which", lambda name: "/usr/bin/docker")

    def docker_control(command, *args, env):
        control.append(args)
        data = b'"sha256:' + b'a' * 64 + b'" null' if args[:2] == ("image", "inspect") else b""
        return subprocess.CompletedProcess(command, 0, data)

    monkeypatch.setattr(plugin, "_docker_control", docker_control)
    return plugin, call, control


def _mount(argv, name):
    return Path(next(value.split(":", 1)[0] for value in argv if f":/workspace/{name}:" in value))


def test_sandbox_fixed_isolation_and_successful_ingestion(docker_run, monkeypatch, tmp_path):
    plugin, call, control = docker_run
    invocations = []

    def execute(docker, env, argv, name, out_fd, timeout):
        invocations.append(argv)
        source = _mount(argv, "in")
        output = _mount(argv, "out")
        assert source.parent == output.parent
        assert not source.is_relative_to(tmp_path)
        assert (source / "script.py").stat().st_mode & 0o777 == 0o444
        assert (source / "script.py").read_text() == "pass"
        assert env == {"PATH": os.defpath}
        assert timeout == 120
        (output / "表.csv").write_text("name,amount\nx,12")
        (output / "plot.png").write_bytes(plugin._PNG_MAGIC + b"png fixture")
        return 0, "ok", ""

    monkeypatch.setattr(plugin, "_execute_sandbox", execute)
    result = call("run_general_python_sandbox", {"code": "pass"})
    assert result["success"] and result["stdout"] == "ok"
    argv, = invocations
    assert {
        "--rm", "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
        "--pids-limit=64", "--memory=512m", "--cpus=1.0", "--user=65534:65534", "--pull=never",
    } <= set(argv)
    assert argv.count("-v") == 2
    assert argv[-4:] == ["--entrypoint", "python3", "sha256:" + "a" * 64, "/workspace/in/script.py"]
    assert control[0][0] == "info"
    assert not _mount(argv, "out").parent.exists()
    artifacts = {artifact["filename"]: artifact for artifact in result["artifacts"]}
    for name, payload in {"表.csv": b"name,amount\r\nx,12\r\n", "plot.png": plugin._PNG_MAGIC + b"png fixture"}.items():
        record = artifacts[name]
        assert (tmp_path / "general" / record["artifact_id"] / name).read_bytes() == payload


@pytest.mark.parametrize("invalid", [
    "symlink", "hardlink", "directory", "fifo", "hidden", "extension", "png", "binary", "secret",
    "file_size", "total_size", "count",
])
def test_sandbox_rejects_entire_invalid_batch(docker_run, monkeypatch, tmp_path, invalid):
    plugin, call, _ = docker_run
    workspaces = []

    def execute(docker, env, argv, name, out_fd, timeout):
        output = _mount(argv, "out")
        workspaces.append(output.parent)
        good = output / "a.txt"
        good.write_text("valid")
        bad = output / "bad.txt"
        if invalid == "symlink":
            bad.symlink_to(good)
        elif invalid == "hardlink":
            bad.hardlink_to(good)
        elif invalid == "directory":
            bad.mkdir()
        elif invalid == "fifo":
            os.mkfifo(bad)
        elif invalid == "hidden":
            (output / ".env").write_text("x")
        elif invalid == "extension":
            (output / "bad.html").write_text("x")
        elif invalid == "png":
            (output / "bad.png").write_text("not an image")
        elif invalid == "binary":
            bad.write_bytes(b"\xff")
        elif invalid == "secret":
            bad.write_text("DISCORD_BOT_TOKEN=example")
        else:
            count = {"file_size": 1, "total_size": 2, "count": 4}[invalid]
            for index in range(count):
                with (output / f"{index}.txt").open("wb") as stream:
                    stream.truncate(plugin._MAX_FILE + (invalid == "file_size"))
        return 0, "", ""

    monkeypatch.setattr(plugin, "_execute_sandbox", execute)
    result = call("run_general_python_sandbox", {"code": "pass", "timeout_seconds": 10})
    assert result["error"] in {"sandbox_output_invalid", "sandbox_output_limit"}
    assert not (tmp_path / "registry.db").exists()
    assert not workspaces[0].exists()


def test_sandbox_empty_and_failed_execution(docker_run, monkeypatch, tmp_path):
    plugin, call, _ = docker_run
    monkeypatch.setattr(plugin, "_execute_sandbox", lambda *args: (0, "", ""))
    assert call("run_general_python_sandbox", {"code": "pass"})["artifacts"] == []
    monkeypatch.setattr(plugin, "_execute_sandbox", lambda *args: (7, "", "error"))
    failed = call("run_general_python_sandbox", {"code": "pass"})
    assert failed["error"] == "sandbox_execution_failed" and failed["exit_code"] == 7
    assert not (tmp_path / "registry.db").exists()


def test_sandbox_unavailable_does_not_execute_host_code(docker_run, monkeypatch):
    plugin, call, control = docker_run
    monkeypatch.setattr(plugin.shutil, "which", lambda name: None)
    assert call("run_general_python_sandbox", {"code": "pass"})["error"] == "docker_unavailable"
    assert not control
    monkeypatch.setattr(plugin.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(plugin, "_docker_control", lambda *args, **kwargs: subprocess.CompletedProcess(args, 1))
    assert call("run_general_python_sandbox", {"code": "pass"})["error"] == "docker_unavailable"


@pytest.mark.parametrize("args", [
    {"code": ""}, {"code": "pass", "timeout_seconds": True},
    {"code": "pass", "timeout_seconds": 121}, {"code": "pass", "path": "/"},
])
def test_sandbox_rejects_invalid_arguments_before_docker(docker_run, args):
    _, call, control = docker_run
    assert not call("run_general_python_sandbox", args)["success"]
    assert not control


def test_sandbox_timeout_reaps_named_container(docker_run, monkeypatch):
    plugin, call, control = docker_run
    invocations = []

    class Process:
        stopped = False

        def __enter__(self):
            return self

        def __exit__(self, *_):
            assert self.stopped

        def poll(self):
            return -9 if self.stopped else None

        def kill(self):
            self.stopped = True

        def wait(self):
            assert self.stopped
            return -9

    def popen(argv, **kwargs):
        invocations.append(argv)
        return Process()

    def timeout(*args):
        raise plugin._SandboxError("sandbox_timeout")

    monkeypatch.setattr(plugin.subprocess, "Popen", popen)
    monkeypatch.setattr(plugin, "_sandbox_capture", timeout)
    assert call("run_general_python_sandbox", {"code": "pass", "timeout_seconds": 1})["error"] == "sandbox_timeout"
    argv, = invocations
    assert control[-1] == ("rm", "-f", argv[argv.index("--name") + 1])
    assert not _mount(argv, "out").parent.exists()


def test_sandbox_stream_redaction_and_truncation(docker_run):
    plugin, _, _ = docker_run
    assert plugin._safe_stream(bytearray(b"okay"), False) == "okay"
    assert plugin._safe_stream(bytearray(b"DISCORD_BOT_TOKEN=short"), False) == "[REDACTED]"
    assert plugin._safe_stream(bytearray(b"RESTRICTED"), False) == "[REDACTED]"
    assert plugin._safe_stream(bytearray(b"a" * plugin._MAX_STREAM), True) == "[TRUNCATED]"


@pytest.mark.live
def test_real_docker_sandbox_produces_owned_csv(artifact_tools, monkeypatch, tmp_path):
    _, _, call = artifact_tools
    docker = shutil.which("docker")
    image = os.getenv("TEST_GENERAL_SANDBOX_IMAGE", "python:3.11-alpine")
    if not docker or subprocess.run(
        [docker, "--host", "unix:///var/run/docker.sock", "image", "inspect", image],
        capture_output=True, check=False, timeout=10,
    ).returncode:
        pytest.skip(f"local Docker image {image} is unavailable")
    monkeypatch.setenv("GENERAL_SANDBOX_DOCKER_IMAGE", image)
    result = call("run_general_python_sandbox", {"code": """
import csv
import os
from pathlib import Path

assert os.getuid() == 65534
assert not Path('/var/run/docker.sock').exists()
assert sorted(p.name for p in Path('/sys/class/net').iterdir()) == ['lo']
with open('result.csv', 'w', newline='') as output:
    csv.writer(output).writerow(['total', sum([1, 2, 3])])
print('calculated')
"""})
    assert result["success"], result
    assert result["stdout"] == "calculated\n"
    artifact, = result["artifacts"]
    assert (tmp_path / "general" / artifact["artifact_id"] / "result.csv").read_bytes() == b"total,6\r\n"
