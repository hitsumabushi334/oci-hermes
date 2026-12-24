"""Researcher X / Reddit reads through opencli attached to the Bot Desktop browser."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import types
import urllib.parse
from types import SimpleNamespace

import pytest
import yaml

from _support import REPO_ROOT, prepend_path

prepend_path(REPO_ROOT)

from runtime.social_search import SocialSearchError, build_opencli_call, parse_opencli_output  # noqa: E402

BIN = "/opt/opencli/bin/opencli"
TOOLS = ("x_search", "x_thread", "reddit_search", "reddit_comments")


def _ok(data) -> str:
    """opencli 2.0.2 `-f json` success wire (src/command-output.ts emitResult)."""
    return json.dumps({"ok": True, "data": data})


def _failure(code, message, hint=None) -> str:
    """opencli 2.0.2 failure wire on stdout (src/command-output.ts emitFailure)."""
    error = {"code": code, "message": message, "exitCode": 1}
    if hint:
        error["hint"] = hint
    return json.dumps({"ok": False, "error": error})


@pytest.fixture
def registry(monkeypatch):
    module = types.ModuleType("tools.registry")
    module.tool_result = lambda data=None, **kwargs: json.dumps(data if data is not None else kwargs, ensure_ascii=False)
    module.tool_error = lambda message, **extra: json.dumps({"error": str(message), **extra}, ensure_ascii=False)
    package = types.ModuleType("tools")
    package.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", package)
    monkeypatch.setitem(sys.modules, "tools.registry", module)


def _load_plugin():
    plugin_dir = REPO_ROOT / "plugins" / "secretary_social_search"
    spec = importlib.util.spec_from_file_location("hermes_plugin_secretary_social_search", plugin_dir / "__init__.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Runner:
    def __init__(self, stdout=_ok([]), returncode=0, stderr="", raises=None) -> None:
        self.calls: list[tuple[list[str], dict, float]] = []
        self.result = SimpleNamespace(stdout=stdout, returncode=returncode, stderr=stderr)
        self.raises = raises

    def __call__(self, argv, *, env, timeout):
        self.calls.append((argv, env, timeout))
        if self.raises is not None:
            raise self.raises
        return self.result


class _Lease:
    """bots.desktop.lease: the human's Take over bumps ``epoch``; while held, agents are refused."""

    class HumanHasControl(RuntimeError):
        pass

    def __init__(self, human_holds=False) -> None:
        self.human_holds = human_holds
        self.epoch = 1

    def assert_agent_may_act(self):
        if self.human_holds:
            raise self.HumanHasControl("A human has control of the bot's screen.")
        return SimpleNamespace(epoch=self.epoch)

    def get(self):
        return SimpleNamespace(epoch=self.epoch)


class _Cdp:
    """The Bot Desktop browser's DevTools HTTP endpoints (/json/new, /json/close)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, port, method, path):
        assert port == 9333
        self.calls.append((method, path))
        return {"id": "TAB-1", "type": "page"} if path.startswith("/json/new") else None


def _tools(registry, runner, port=9333, lease=None, cdp=None):
    plugin = _load_plugin()
    plugin.configure(
        runner=runner, cdp_port=lambda: port, opencli_bin=BIN, lease=lease or _Lease(), cdp_json=cdp or _Cdp()
    )
    entries: dict[str, dict] = {}
    plugin.register(SimpleNamespace(register_tool=lambda **kw: entries.setdefault(kw["name"], kw)))
    return entries


def _call(entries, name, args):
    return json.loads(entries[name]["handler"](args, task_id="t-1"))


@pytest.mark.parametrize("instance, port", [(None, None), ((9333, "/devtools/browser/example", 123), 9333)])
def test_bot_desktop_cdp_discovery_uses_the_profile_browser(registry, monkeypatch, tmp_path, instance, port):
    package = types.ModuleType("browser")
    package.__path__ = []
    desktop_profile = types.ModuleType("browser.desktop_profile")
    desktop_profile.profile_dir = lambda: tmp_path
    launcher = types.ModuleType("browser.launcher")

    def running_instance(user_data_dir):
        assert user_data_dir == str(tmp_path)
        return instance

    launcher.running_instance = running_instance
    monkeypatch.setitem(sys.modules, "browser", package)
    monkeypatch.setitem(sys.modules, desktop_profile.__name__, desktop_profile)
    monkeypatch.setitem(sys.modules, launcher.__name__, launcher)

    assert _load_plugin()._bot_desktop_cdp_port() == port


def _argv(tool, args):
    return build_opencli_call(BIN, tool, args).argv


def test_x_search_argv() -> None:
    assert _argv("x_search", {"query": "Qwen3.8 release", "limit": 10, "filter": "live"}) == [
        BIN, "twitter", "search", "Qwen3.8 release", "--filter", "live", "--limit", "10", "-f", "json",
    ]


def test_x_thread_argv_accepts_an_id_or_a_status_url() -> None:
    assert _argv("x_thread", {"tweet": "1234567890"}) == [
        BIN, "twitter", "thread", "1234567890", "--limit", "30", "-f", "json",
    ]
    url = "https://x.com/jack/status/20"
    assert _argv("x_thread", {"tweet": url, "limit": 80})[3:6] == [url, "--limit", "80"]
    assert _argv("x_thread", {"tweet": "https://twitter.com/jack/status/20"})[3] == "https://twitter.com/jack/status/20"


def test_reddit_search_argv() -> None:
    args = {"query": "local llm", "subreddit": "LocalLLaMA", "sort": "top", "time": "week"}
    assert _argv("reddit_search", args) == [
        BIN, "reddit", "search", "local llm", "--subreddit", "LocalLLaMA",
        "--sort", "top", "--time", "week", "--limit", "15", "-f", "json",
    ]


def test_reddit_comments_argv_reads_the_post_never_the_comment_writer() -> None:
    assert _argv("reddit_comments", {"post": "1abc123"}) == [
        BIN, "reddit", "read", "1abc123", "--sort", "best", "--limit", "20",
        "--depth", "2", "--replies", "5", "-f", "json",
    ]
    url = "https://www.reddit.com/r/LocalLLaMA/comments/1abc123/some_title/"
    argv = _argv("reddit_comments", {"post": url, "sort": "top", "limit": 5, "depth": 3, "replies": 2})
    assert argv[2:4] == ["read", url]
    assert argv[4:12] == ["--sort", "top", "--limit", "5", "--depth", "3", "--replies", "2"]


@pytest.mark.parametrize(
    ("tool", "args", "flag", "sent"),
    [
        ("x_search", {"query": "q", "limit": 0}, "--limit", "1"),
        ("x_search", {"query": "q", "limit": 500}, "--limit", "25"),
        ("x_thread", {"tweet": "1", "limit": 500}, "--limit", "100"),
        ("reddit_search", {"query": "q", "limit": 500}, "--limit", "25"),
        ("reddit_comments", {"post": "abc", "limit": 500}, "--limit", "50"),
        ("reddit_comments", {"post": "abc", "depth": 9}, "--depth", "4"),
        ("reddit_comments", {"post": "abc", "replies": 99}, "--replies", "10"),
    ],
)
def test_numbers_are_clamped(tool, args, flag, sent) -> None:
    argv = _argv(tool, args)
    assert argv[argv.index(flag) + 1] == sent


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("facebook_search", {"query": "q"}),
        ("x_search", {"query": ""}),
        ("x_search", {"query": "   "}),
        ("x_search", {"query": "--help"}),
        ("x_search", {"query": "-f yaml"}),
        ("x_search", {"query": "line\nbreak"}),
        ("x_search", {"query": "q" * 501}),
        ("x_search", {"query": "q", "filter": "latest"}),
        ("x_search", {"query": "q", "limit": "10"}),
        ("x_thread", {"tweet": "--limit"}),
        ("x_thread", {"tweet": "abc"}),
        ("x_thread", {"tweet": "https://evil.example/jack/status/20"}),
        ("x_thread", {"tweet": "https://x.com/jack/status/20?ref=1"}),
        ("reddit_search", {"query": "q", "sort": "controversial"}),
        ("reddit_search", {"query": "q", "time": "decade"}),
        ("reddit_search", {"query": "q", "subreddit": "r/LocalLLaMA"}),
        ("reddit_search", {"query": "q", "subreddit": "--sort"}),
        ("reddit_comments", {"post": "-x"}),
        ("reddit_comments", {"post": "ABC!"}),
        ("reddit_comments", {"post": "https://evil.example/r/x/comments/abc/"}),
        ("reddit_comments", {"post": "abc", "sort": "hot"}),
    ],
)
def test_invalid_arguments_are_refused(tool, args) -> None:
    with pytest.raises(SocialSearchError):
        build_opencli_call(BIN, tool, args)


def test_reddit_comments_bounds_rows_beyond_the_top_level_limit() -> None:
    call = build_opencli_call(BIN, "reddit_comments", {"post": "abc", "limit": 3})
    assert 3 < call.max_rows <= 200


def test_output_is_parsed_bounded_and_clipped() -> None:
    rows = [{"text": "x" * 5000, "author": "a", "likes": 3}] * 40
    parsed = parse_opencli_output(_ok(rows), limit=5)
    assert len(parsed) == 5
    assert len(parsed[0]["text"]) <= 2000
    assert parsed[0]["likes"] == 3


@pytest.mark.parametrize(
    "stdout",
    ["not json", "", "[]", '{"rows": []}', '{"ok": true, "data": {"a": 1}}', '{"ok": true, "data": [1]}'],
    ids=["not-json", "empty", "bare-list", "no-envelope", "data-not-list", "rows-not-objects"],
)
def test_output_outside_the_opencli_envelope_is_an_error(stdout) -> None:
    with pytest.raises(SocialSearchError):
        parse_opencli_output(stdout, limit=5)


def test_null_data_is_an_empty_result() -> None:
    assert parse_opencli_output(_ok(None), limit=5) == []


def test_failure_envelope_surfaces_code_message_and_hint() -> None:
    with pytest.raises(SocialSearchError) as caught:
        parse_opencli_output(_failure("auth_required", "Not logged in to x.com", "Log in on the Bot Desktop"), limit=5)
    text = str(caught.value)
    assert "auth_required" in text and "Not logged in to x.com" in text and "Log in on the Bot Desktop" in text


def test_oversized_output_is_refused_before_decoding() -> None:
    with pytest.raises(SocialSearchError):
        parse_opencli_output(_ok([{"text": "x" * 2_000_000}]), limit=5)


def test_the_four_read_only_tools_share_one_toolset(registry) -> None:
    entries = _tools(registry, _Runner())
    assert set(entries) == set(TOOLS)
    for name, entry in entries.items():
        assert entry["toolset"] == "secretary_social_search", name
        assert entry["schema"]["name"] == name
        assert entry["schema"]["parameters"]["additionalProperties"] is False, name
    assert entries["x_search"]["schema"]["parameters"]["required"] == ["query"]
    assert entries["x_thread"]["schema"]["parameters"]["required"] == ["tweet"]
    assert entries["reddit_search"]["schema"]["parameters"]["required"] == ["query"]
    assert entries["reddit_comments"]["schema"]["parameters"]["required"] == ["post"]


@pytest.mark.parametrize(
    ("name", "args", "command"),
    [
        ("x_search", {"query": "hermes"}, ["twitter", "search"]),
        ("x_thread", {"tweet": "20"}, ["twitter", "thread"]),
        ("reddit_search", {"query": "hermes"}, ["reddit", "search"]),
        ("reddit_comments", {"post": "abc"}, ["reddit", "read"]),
    ],
)
def test_each_tool_runs_opencli_against_the_bot_desktop_browser(registry, monkeypatch, name, args, command) -> None:
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "leak-me")
    runner = _Runner(stdout=_ok([{"title": "post", "url": "https://reddit.com/r/x/1"}]))

    result = _call(_tools(registry, runner), name, args)

    assert result["results"] == [{"title": "post", "url": "https://reddit.com/r/x/1"}]
    assert result["untrusted"] is True
    [(argv, env, timeout)] = runner.calls
    assert argv[1:3] == command
    assert env["OPENCLI_CDP_ENDPOINT"] == "http://127.0.0.1:9333"
    assert "DISCORD_BOT_TOKEN" not in env
    assert 0 < timeout <= 120


def test_missing_browser_returns_actionable_error(registry) -> None:
    runner = _Runner()
    result = _call(_tools(registry, runner, port=None), "x_search", {"query": "q"})
    assert "Bot Desktop" in result["error"]
    assert runner.calls == []


def test_invalid_arguments_never_spawn(registry) -> None:
    runner = _Runner()
    assert "error" in _call(_tools(registry, runner), "x_thread", {"tweet": "--help"})
    assert runner.calls == []


def test_timeout_is_reported(registry) -> None:
    entries = _tools(registry, _Runner(raises=subprocess.TimeoutExpired(cmd="opencli", timeout=90)))
    assert "timed out" in _call(entries, "x_search", {"query": "q"})["error"]


def test_missing_binary_is_reported(registry) -> None:
    entries = _tools(registry, _Runner(raises=FileNotFoundError(BIN)))
    assert "opencli" in _call(entries, "x_search", {"query": "q"})["error"]


def test_failed_command_reports_the_stdout_error_envelope(registry) -> None:
    stdout = _failure("auth_required", "Not logged in to x.com " + "z" * 5000, "Log in on the Bot Desktop")
    entries = _tools(registry, _Runner(returncode=1, stdout=stdout))
    error = _call(entries, "x_search", {"query": "q"})["error"]
    assert "auth_required" in error and "Not logged in" in error and "Log in on the Bot Desktop" in error
    assert len(error) < 1000


def test_failed_command_without_an_envelope_falls_back_to_bounded_stderr(registry) -> None:
    entries = _tools(registry, _Runner(returncode=1, stdout="", stderr="node: bad option\n" + "z" * 5000))
    error = _call(entries, "x_search", {"query": "q"})["error"]
    assert "node: bad option" in error
    assert len(error) < 1000


@pytest.mark.parametrize(
    "runner",
    [_Runner(), _Runner(returncode=1), _Runner(raises=subprocess.TimeoutExpired(cmd="opencli", timeout=90))],
    ids=["ok", "failed", "timeout"],
)
def test_opencli_runs_in_its_own_tab_that_is_closed_afterwards(registry, runner) -> None:
    """The generic browser shares the logged-in cookie jar, so opencli must never leave a shared tab on X/Reddit."""
    cdp = _Cdp()

    _call(_tools(registry, runner, cdp=cdp), "x_search", {"query": "q"})

    [(method, new_path), close] = cdp.calls
    assert method == "PUT" and new_path.startswith("/json/new?about:blank%23")
    marker = urllib.parse.unquote(new_path.split("?", 1)[1])
    [(_argv, env, _timeout)] = runner.calls
    # opencli prefers the target whose url/title contains OPENCLI_CDP_TARGET (src/browser/cdp.ts).
    assert env["OPENCLI_CDP_TARGET"] == marker and len(marker) > len("about:blank#") + 8
    assert close == ("GET", "/json/close/TAB-1")


def test_the_tab_marker_reaches_the_real_devtools_endpoint(registry) -> None:
    """An unescaped '#' would become the request's own fragment and never reach Chrome."""
    import threading
    import urllib.parse
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen: list[tuple[str, str]] = []

    class DevTools(BaseHTTPRequestHandler):
        def _reply(self):
            seen.append((self.command, self.path))
            body = json.dumps({"id": "TAB-9"} if self.path.startswith("/json/new") else "Target is closing").encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_PUT = _reply

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), DevTools)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        plugin = _load_plugin()
        runner = _Runner()
        plugin.configure(runner=runner, cdp_port=lambda: server.server_port, opencli_bin=BIN, lease=_Lease())
        plugin._run_tool("x_search", {"query": "q"})
    finally:
        server.shutdown()

    [(_argv, env, _timeout)] = runner.calls
    [(method, new_path), close] = seen
    # Chrome's /json/new unescapes its query into the new tab's URL.
    assert method == "PUT" and urllib.parse.unquote(new_path.split("?", 1)[1]) == env["OPENCLI_CDP_TARGET"]
    assert close == ("GET", "/json/close/TAB-9")


def test_a_human_takeover_refuses_before_touching_the_browser(registry) -> None:
    runner, cdp = _Runner(), _Cdp()

    result = _call(_tools(registry, runner, lease=_Lease(human_holds=True), cdp=cdp), "x_search", {"query": "q"})

    assert "human" in result["error"].lower()
    assert runner.calls == [] and cdp.calls == []


def test_a_takeover_during_the_run_discards_the_result(registry) -> None:
    lease = _Lease()
    runner = _Runner(stdout=_ok([{"title": "seen while the human was logging in"}]))
    real_call = runner.__call__

    def take_over_mid_run(argv, *, env, timeout):
        lease.epoch += 1
        return real_call(argv, env=env, timeout=timeout)

    result = _call(_tools(registry, take_over_mid_run, lease=lease), "x_search", {"query": "q"})

    assert "results" not in result and "human" in result["error"].lower()


def test_researcher_browser_cannot_open_the_logged_in_sites() -> None:
    """The Bot Desktop cookie jar is shared, so the generic browser/web tools must not reach X or Reddit."""
    from runtime.config import RuntimeSettings, render_gateway_config, render_profile_configs

    settings = RuntimeSettings(discord_guild_id="guild-1", general_channel_id="general-1", calendar_channel_id="calendar-1")
    profiles = render_profile_configs(settings)
    blocklist = profiles["researcher"]["security"]["website_blocklist"]
    assert blocklist["enabled"] is True
    assert {"x.com", "twitter.com", "reddit.com", "redd.it"} <= set(blocklist["domains"])
    assert "website_blocklist" not in profiles["general"]["security"]
    assert "website_blocklist" not in render_gateway_config(settings)["security"]
    for config in [*profiles.values(), render_gateway_config(settings)]:
        assert config["security"]["redact_secrets"] is True


def test_only_the_researcher_enables_social_search() -> None:
    from runtime.config import RuntimeSettings, render_gateway_config, render_profile_configs

    settings = RuntimeSettings(discord_guild_id="guild-1", general_channel_id="general-1", calendar_channel_id="calendar-1")
    for profile_id, config in render_profile_configs(settings).items():
        enabled = profile_id == "researcher"
        assert ("secretary_social_search" in config["plugins"]["enabled"]) == enabled, profile_id
        assert ("secretary_social_search" in config["toolsets"]) == enabled, profile_id
    assert "secretary_social_search" not in render_gateway_config(settings)["plugins"]["enabled"]


def test_plugin_manifest_lists_the_four_tools() -> None:
    manifest = yaml.safe_load((REPO_ROOT / "plugins" / "secretary_social_search" / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["provides_tools"] == list(TOOLS)


def test_bot_desktop_runs_on_the_gateway_host_so_opencli_can_attach() -> None:
    doc = yaml.safe_load((REPO_ROOT / "config" / "bot_desktop.yml").read_text(encoding="utf-8"))
    assert doc["settings"]["placement"] == "gateway"


def test_opencli_is_pinned() -> None:
    lock = yaml.safe_load((REPO_ROOT / "versions.lock.yml").read_text(encoding="utf-8"))
    assert lock["opencli"]["version"] == "2.0.2"
    assert lock["opencli"]["package"] == "@jackwener/opencli"
    assert lock["opencli"]["install_prefix"] == "/opt/opencli"


def test_install_script_provisions_opencli_with_the_bot_desktop() -> None:
    text = (REPO_ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    guard = (
        'if [[ "${INSTALL_OPENCLI:-auto}" == "1" || '
        '( "${INSTALL_OPENCLI:-auto}" == "auto" && "${BOT_DESKTOP_PROFILE_COUNT}" != "0" ) ]]; then'
    )
    assert text.count(guard) == 1
    assert text.index("BOT_DESKTOP_PROFILE_COUNT=") < text.index(guard)
    block = text[text.index(guard) :].split("\nfi\n", 1)[0]
    [install_line] = [line for line in block.splitlines() if "npm install" in line]
    assert "--ignore-scripts" in install_line and "@jackwener/opencli@" in install_line
    assert "20.18.1" in block, "Node version floor must be checked before installing"
    assert "--version" in block, "the installed opencli version must be verified"
    env_example = (REPO_ROOT / "deployment" / "oci" / "gateway.env.example").read_text(encoding="utf-8")
    assert "INSTALL_OPENCLI" in env_example
