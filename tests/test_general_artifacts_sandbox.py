from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess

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


def _envelope(files=(), *, exit_code=0, stdout="", stderr=""):
    return json.dumps({
        "exit_code": exit_code, "stdout": stdout, "stderr": stderr,
        "files": [{"name": name, "content_b64": base64.b64encode(data).decode()} for name, data in files],
    }).encode()


def test_sandbox_fixed_isolation_and_successful_ingestion(docker_run, monkeypatch, tmp_path):
    plugin, call, control = docker_run
    invocations = []

    def execute(argv, env, request, timeout):
        invocations.append(argv)
        assert json.loads(request) == {"code": "pass"}
        assert env == {"PATH": os.defpath}
        assert timeout == 120
        return _envelope([("表.csv", b"name,amount\nx,12"), ("plot.png", plugin._PNG_MAGIC)], stdout="ok")

    monkeypatch.setattr(plugin, "_execute_sandbox", execute)
    result = call("run_general_python_sandbox", {"code": "pass"})
    assert result["success"] and result["stdout"] == "ok"
    argv, = invocations
    assert {
        "-i", "--rm", "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
        "--pids-limit=64", "--memory=512m", "--cpus=1.0", "--user=65534:65534", "--pull=never",
        "--tmpfs=/workspace/out:rw,noexec,nosuid,nodev,size=20m,mode=1777",
    } <= set(argv)
    assert "-v" not in argv and "--mount" not in argv
    assert argv[-7:-5] == ["-I", "-c"]
    assert control[0][0] == "info"
    artifacts = {artifact["filename"]: artifact for artifact in result["artifacts"]}
    for name, payload in {"表.csv": b"name,amount\r\nx,12\r\n", "plot.png": plugin._PNG_MAGIC}.items():
        record = artifacts[name]
        assert (tmp_path / "general" / record["artifact_id"] / name).read_bytes() == payload


@pytest.mark.parametrize("invalid", [
    "traversal", "hidden", "extension", "png", "binary", "secret", "file_size", "total_size", "count", "envelope",
])
def test_sandbox_rejects_entire_invalid_batch(docker_run, monkeypatch, tmp_path, invalid):
    plugin, call, control = docker_run
    bad = {
        "traversal": ("a/b.txt", b"x"), "hidden": (".env", b"x"), "extension": ("bad.html", b"x"),
        "png": ("bad.png", b"not an image"), "binary": ("bad.txt", b"\xff"),
        "secret": ("bad.txt", b"DISCORD_BOT_TOKEN=example"),
    }
    if invalid == "envelope":
        envelope = b"not an envelope"
    elif invalid in bad:
        envelope = _envelope([("good.txt", b"valid"), bad[invalid]])
    else:
        monkeypatch.setattr(plugin, "_MAX_FILE", 12)
        monkeypatch.setattr(plugin, "_MAX_OUTPUT_TOTAL", 24)
        count = {"file_size": 1, "total_size": 2, "count": 4}[invalid]
        envelope = _envelope([
            ("good.txt", b"valid"), *[(f"{i}.txt", b"x" * (12 + (invalid == "file_size"))) for i in range(count)],
        ])
    monkeypatch.setattr(plugin, "_execute_sandbox", lambda *args: envelope)
    result = call("run_general_python_sandbox", {"code": "pass", "timeout_seconds": 10})
    assert result["error"] in {"sandbox_output_invalid", "sandbox_output_limit"}
    assert not (tmp_path / "registry.db").exists()
    assert control[-1][:2] == ("rm", "-f")


def test_sandbox_empty_and_failed_execution(docker_run, monkeypatch, tmp_path):
    plugin, call, _ = docker_run
    monkeypatch.setattr(plugin, "_execute_sandbox", lambda *args: _envelope())
    assert call("run_general_python_sandbox", {"code": "pass"})["artifacts"] == []
    monkeypatch.setattr(plugin, "_execute_sandbox", lambda *args: _envelope(exit_code=7, stderr="error"))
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
import multiprocessing
import os
from pathlib import Path

def calculate():
    assert os.getuid() == 65534
    assert not Path('/var/run/docker.sock').exists()
    assert sorted(p.name for p in Path('/sys/class/net').iterdir()) == ['lo']
    with open('result.csv', 'w', newline='') as output:
        csv.writer(output).writerow(['total', sum([1, 2, 3])])

if __name__ == '__main__':
    assert __file__ == '/tmp/user_script.py'
    process = multiprocessing.get_context('spawn').Process(target=calculate)
    process.start()
    process.join()
    assert process.exitcode == 0
    print('calculated')
"""})
    assert result["success"], result
    assert result["stdout"] == "calculated\n"
    artifact, = result["artifacts"]
    assert (tmp_path / "general" / artifact["artifact_id"] / "result.csv").read_bytes() == b"total,6\r\n"
    rejected = call("run_general_python_sandbox", {"code": "import os; os.symlink('/tmp', 'link.txt')"})
    assert rejected["error"] == "sandbox_output_invalid"
    rejected = call("run_general_python_sandbox", {"code": "import os; os.mkdir('directory')"})
    assert rejected["error"] == "sandbox_output_invalid"
