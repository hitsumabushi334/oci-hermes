from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest
import yaml

from runtime.github_review import (
    build_cron_argv,
    build_webhook_subscribe_argv,
    load_github_review_config,
    validate_github_review_config,
)

ROOT = Path(__file__).parents[1]
SKILL = ROOT / "services" / "skills" / "github-pr-review" / "SKILL.md"
TOKEN_RE = re.compile(r"(ghp_|github_pat_|gho_|ghs_)[A-Za-z0-9_]{8,}")


def _valid() -> dict:
    return {
        "schema_version": 1,
        "repositories": ["example-org/example-repo", "octo/hello.world"],
        "mode": "poll",
        "poll_schedule": "*/15 * * * *",
        "deliver": "discord",
        "discord_route": "reviewer-channel",
        "reviewer_login": "oci-hermes-bot",
    }


def _yaml(name: str) -> dict:
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))


def test_shipped_config_loads_and_validates() -> None:
    config = load_github_review_config()
    assert config["mode"] in {"poll", "webhook"}
    assert config["repositories"]


def test_valid_config_roundtrips() -> None:
    assert validate_github_review_config(_valid())["repositories"] == [
        "example-org/example-repo",
        "octo/hello.world",
    ]


@pytest.mark.parametrize(
    "repo", ["noslash", "a/b/c", "-bad/repo", "owner/", "/repo", "owner/re po", "ow ner/repo", "o/r;rm"]
)
def test_bad_repository_pattern_rejected(repo: str) -> None:
    doc = _valid()
    doc["repositories"] = [repo]
    with pytest.raises(ValueError):
        validate_github_review_config(doc)


def test_empty_repository_allowlist_rejected() -> None:
    doc = _valid()
    doc["repositories"] = []
    with pytest.raises(ValueError):
        validate_github_review_config(doc)


def test_bad_mode_rejected() -> None:
    doc = _valid()
    doc["mode"] = "push"
    with pytest.raises(ValueError):
        validate_github_review_config(doc)


def test_unknown_key_rejected() -> None:
    doc = _valid()
    doc["token"] = "x"
    with pytest.raises(ValueError):
        validate_github_review_config(doc)


@pytest.mark.parametrize("schedule", ["", "   ", "*/15 * * *"])
def test_bad_schedule_rejected(schedule: str) -> None:
    doc = _valid()
    doc["poll_schedule"] = schedule
    with pytest.raises(ValueError):
        validate_github_review_config(doc)


@pytest.mark.parametrize("login", ["", "-bad", "has space", "a/b", "x" * 40])
def test_bad_reviewer_login_rejected(login: str) -> None:
    doc = _valid()
    doc["reviewer_login"] = login
    with pytest.raises(ValueError, match="reviewer_login"):
        validate_github_review_config(doc)


def test_missing_reviewer_login_rejected() -> None:
    doc = _valid()
    del doc["reviewer_login"]
    with pytest.raises(ValueError, match="missing keys"):
        validate_github_review_config(doc)


def test_cron_argv_is_fixed_and_lists_only_allowlisted_repos(tmp_path: Path) -> None:
    routes = tmp_path / "discord-routes.yml"
    routes.write_text(
        "schema_version: \"3.0.0\"\n"
        "routes:\n"
        "  - name: reviewer-channel\n"
        "    chat_id: \"123456789012345678\"\n"
        "    profile: reviewer\n"
        "    enabled: true\n",
        encoding="utf-8",
    )
    config = validate_github_review_config(_valid())
    argv = build_cron_argv(config, routes_path=routes)
    assert argv[:5] == ["hermes", "-p", "reviewer", "cron", "create"]
    assert argv[5] == "*/15 * * * *"
    assert argv[7:] == [
        "--name",
        "github-pr-review",
        "--deliver",
        "discord:123456789012345678",
        "--skill",
        "github-pr-review",
        "--script",
        "github_review_pending.py",
    ]
    prompt = argv[6]
    assert "pre-run script" in prompt
    assert "example-org/example-repo" in prompt
    assert "octo/hello.world" in prompt
    found = set(re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", prompt))
    assert found == set(config["repositories"])


def test_cron_argv_fails_closed_when_discord_route_unresolved(tmp_path: Path) -> None:
    routes = tmp_path / "discord-routes.yml"
    routes.write_text("schema_version: \"3.0.0\"\nroutes: []\n", encoding="utf-8")
    config = validate_github_review_config(_valid())
    with pytest.raises(ValueError, match="discord_route"):
        build_cron_argv(config, routes_path=routes)


def test_cron_argv_rejects_a_route_bound_to_another_profile(tmp_path: Path) -> None:
    # Review output carries attacker-controlled PR text; it must never land in a
    # business or admin channel because of a typo or stale route name.
    routes = tmp_path / "discord-routes.yml"
    routes.write_text(
        "schema_version: \"3.0.0\"\n"
        "routes:\n"
        "  - name: reviewer-channel\n"
        "    chat_id: \"123456789012345678\"\n"
        "    profile: bot_admin\n",
        encoding="utf-8",
    )
    config = validate_github_review_config(_valid())
    with pytest.raises(ValueError, match="reviewer"):
        build_cron_argv(config, routes_path=routes)


def test_cron_argv_log_deliver_skips_route_resolution(tmp_path: Path) -> None:
    routes = tmp_path / "discord-routes.yml"
    routes.write_text("schema_version: \"3.0.0\"\nroutes: []\n", encoding="utf-8")
    doc = _valid()
    doc["deliver"] = "log"
    config = validate_github_review_config(doc)
    argv = build_cron_argv(config, routes_path=routes)
    assert argv[argv.index("--deliver") + 1] == "log"


def test_cron_pre_run_shim_delegates_to_deterministic_dedupe() -> None:
    shim = ROOT / "services" / "scripts" / "github_review_pending.py"
    text = shim.read_text(encoding="utf-8")
    assert "from runtime.github_review import main" in text
    assert "subprocess" not in text and "GH_TOKEN" not in text
    install = (ROOT / "deployment" / "oci" / "install.sh").read_text(encoding="utf-8")
    assert "profiles/reviewer/scripts" in install
    assert "github_review_pending.py" in install


def test_webhook_argv_documented_shape(tmp_path: Path) -> None:
    routes = tmp_path / "discord-routes.yml"
    routes.write_text(
        "schema_version: \"3.0.0\"\n"
        "routes:\n"
        "  - name: reviewer-channel\n"
        "    chat_id: \"123456789012345678\"\n"
        "    profile: reviewer\n"
        "    enabled: true\n",
        encoding="utf-8",
    )
    doc = _valid()
    doc["mode"] = "webhook"
    argv = build_webhook_subscribe_argv(
        validate_github_review_config(doc), routes_path=routes
    )
    assert argv[:4] == ["hermes", "webhook", "subscribe", "github-pr-review"]
    for flag, value in (
        ("--events", "pull_request"),
        ("--skills", "github-pr-review"),
        ("--deliver", "discord:123456789012345678"),
        ("--deliver-chat-id", "123456789012345678"),
        ("--route-profile", "reviewer"),
    ):
        assert argv[argv.index(flag) + 1] == value
    assert not TOKEN_RE.search(" ".join(argv))


def test_rendered_outputs_never_contain_token_values(tmp_path: Path) -> None:
    routes = tmp_path / "discord-routes.yml"
    routes.write_text(
        "schema_version: \"3.0.0\"\n"
        "routes:\n"
        "  - name: reviewer-channel\n"
        "    chat_id: \"123456789012345678\"\n"
        "    profile: reviewer\n"
        "    enabled: true\n",
        encoding="utf-8",
    )
    config = validate_github_review_config(_valid())
    rendered = json.dumps(
        [
            build_cron_argv(config, routes_path=routes),
            build_webhook_subscribe_argv(config, routes_path=routes),
        ]
    )
    assert not TOKEN_RE.search(rendered)
    assert "GH_TOKEN" not in rendered
    raw = (ROOT / "config" / "github_review.yml").read_text(encoding="utf-8")
    assert not TOKEN_RE.search(raw)


def test_reviewer_policy_has_no_business_or_write_capabilities() -> None:
    policy = _yaml("policy/profiles.yml")["profiles"]["reviewer"]
    config = _yaml("config/profiles.yml")["profiles"]["reviewer"]
    assert policy["classification_ceiling"] == "INTERNAL"
    assert config["classification_ceiling"] == "INTERNAL"
    assert policy["allowed_targets"] == []
    assert config["allowed_targets"] == []
    assert policy["allowed_capabilities"] == config["allowed_capabilities"]
    for capability in policy["allowed_capabilities"]:
        assert capability in {"github.pr_read", "github.pr_review_comment"}
        assert not capability.startswith(
            ("mail.", "schedule.", "knowledge.", "kanban.", "control_plane.", "operations.")
        )
        assert capability not in {"repo_write", "specialist.message", "delegate_task", "message_agent"}
        assert not capability.startswith("shared_reference.")
    # no profile may delegate work to the reviewer except nobody
    assert policy["allowed_initiators"] == []
    for other, entry in _yaml("policy/profiles.yml")["profiles"].items():
        assert "reviewer" not in entry["allowed_targets"], other


def test_reviewer_toolsets_are_minimal() -> None:
    toolsets = _yaml("config/toolsets.yml")
    policy = toolsets["profile_toolsets"]["reviewer"]
    assert set(policy["allow"]) <= {"secretary_current_datetime", "secretary_github_review"}
    assert "terminal" not in toolsets["toolset_catalog"]
    assert "secretary_github_cli" not in toolsets["toolset_catalog"]
    assert "terminal" not in policy["allow"]
    for forbidden in (
        "secretary_bridge",
        "secretary_calendar",
        "secretary_mail",
        "gmail",
        "secretary_reference_read",
        "secretary_librarian",
        "secretary_ops",
        "secretary_control_plane",
        "secretary_pi",
        "kanban",
        "file",
        "code_execution",
        "web",
    ):
        assert forbidden not in policy["allow"]
    assert policy["credential_scopes"] == ["github-pr-review"]
    assert "shared-reference" not in " ".join(policy["credential_scopes"])


def test_no_profile_renders_the_generic_terminal(tmp_path: Path) -> None:
    # PR text is attacker-controlled; the reviewer reads PRs through fixed-argv
    # tools only, so no profile (reviewer included) gets a shell.
    from runtime.config import RuntimeSettings, render_profile_configs

    rendered = render_profile_configs(
        RuntimeSettings(
            discord_guild_id="guild-1",
            general_channel_id="general-1",
            calendar_channel_id="calendar-1",
        )
    )
    assert "secretary_github_review" in rendered["reviewer"]["toolsets"]
    for profile_id, config in rendered.items():
        assert "terminal" not in config["toolsets"], profile_id


def test_reviewer_is_isolated_from_shared_memory_recall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The reviewer reads attacker-controlled PR text and posts publicly, so
    # provider auto-recall must not feed it shared-memory facts.
    monkeypatch.setenv("SECRETARY_INSTALL_SUPERMEMORY", "1")
    memory = _yaml("config/memory.yml")
    from runtime.config import load_profiles_doc, supermemory_profile_settings

    assert supermemory_profile_settings("reviewer", memory, load_profiles_doc()) is None


def test_reviewer_permissions_deny_merge_and_approve() -> None:
    permissions = _yaml("config/permissions.yml")["profile_permissions"]["reviewer"]
    assert permissions["github.pr_read"]["approval_required"] is False
    assert permissions["github.pr_review_comment"]["approval_required"] is False
    for denied in ("github.pr_merge", "github.pr_approve", "github.push", "external.write"):
        assert permissions[denied]["effect"] == "deny"
    assert _yaml("policy/permissions.yml")["profile_permissions"]["reviewer"] == permissions


def test_reviewer_prompt_layers_exist() -> None:
    for name in ("SOUL.md", "system-prompt.md"):
        assert (ROOT / "profiles" / "reviewer" / name).read_text(encoding="utf-8").strip()


def test_skill_declares_marker_contract_and_forbids_writes() -> None:
    text = SKILL.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    assert "name: github-pr-review" in text
    assert "<!-- oci-hermes-review sha=<head_sha> -->" in text
    for tool in (
        "github_pr_view(repo, number)",
        "github_pr_diff(repo, number)",
        "github_review_post(repo, number, head_sha, body)",
    ):
        assert tool in text
    # The reviewer has no shell, so the skill must not instruct shell `gh` reads.
    assert "gh api --paginate" not in text
    # Cron denies heredocs: posting must use the fixed plugin, not terminal.
    assert "HERMES_REVIEW_EOF" not in text
    assert "<temp-path>" not in text
    for forbidden in ("gh pr merge", "git push", "gh pr review --approve", "--request-changes"):
        assert forbidden in text  # listed in the explicit prohibition section
    prohibitions = text.split("## 禁止事項", 1)[1]
    for word in ("merge", "push", "approve", "request-changes"):
        assert word in prohibitions
    assert "config/github_review.yml" in text or "許可リスト" in text
    assert not TOKEN_RE.search(text)


def test_runbook_documents_least_privilege_token() -> None:
    runbook = (ROOT / "deployment" / "runbook.md").read_text(encoding="utf-8")
    assert "github-pr-review" in runbook
    assert "Pull requests: Read and write" in runbook
    assert "Contents: Read" in runbook


def test_config_copy_is_not_mutated_by_validation() -> None:
    doc = _valid()
    snapshot = copy.deepcopy(doc)
    validate_github_review_config(doc)
    assert doc == snapshot


def test_review_post_plugin_is_enabled_only_for_reviewer() -> None:
    from runtime.config import RuntimeSettings, render_gateway_config, render_profile_configs

    settings = RuntimeSettings(discord_guild_id="g", general_channel_id="g", calendar_channel_id="c")
    for profile, config in render_profile_configs(settings).items():
        assert ("secretary_github_review" in config["plugins"]["enabled"]) == (profile == "reviewer")
        assert ("secretary_github_review" in config["toolsets"]) == (profile == "reviewer")
    assert "secretary_github_review" not in render_gateway_config(settings)["plugins"]["enabled"]


def _load_review_plugin(monkeypatch, pending=None):
    import importlib.util
    import sys
    import tempfile
    import types

    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **extra: json.dumps(data if data is not None else extra)
    registry.tool_error = lambda message, **extra: json.dumps({"error": str(message), **extra})
    tools = types.ModuleType("tools")
    tools.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)
    # The pre-run script's pending ledger; by default PRs 1 and 7 at head "a"*40.
    from runtime.github_review import PENDING_LEDGER_ENV, write_pending_ledger

    ledger = Path(tempfile.mkdtemp()) / "pending.json"
    monkeypatch.setenv(PENDING_LEDGER_ENV, str(ledger))
    if pending is None:
        pending = [
            {"repository": "octo/hello.world", "number": number, "head_sha": "a" * 40}
            for number in (1, 7)
        ]
    write_pending_ledger(pending)
    path = ROOT / "plugins/secretary_github_review/__init__.py"
    assert path.is_file(), "reviewer needs a fixed non-shell posting plugin"
    spec = importlib.util.spec_from_file_location("review_post_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "load_github_review_config", _valid)
    return module


def _fake_gh(head: str, *, state: str = "OPEN", draft: bool = False, reviews=(), post_rc: int = 0, post_stderr: str = ""):
    from types import SimpleNamespace

    calls = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[1:3] == ["pr", "view"]:
            out = json.dumps({"headRefOid": head, "state": state, "isDraft": draft})
            return SimpleNamespace(returncode=0, stdout=out, stderr="")
        if argv[1] == "api":
            return SimpleNamespace(returncode=0, stdout=json.dumps(list(reviews)), stderr="")
        return SimpleNamespace(returncode=post_rc, stdout="", stderr=post_stderr)

    return runner, calls


def test_review_post_uses_fixed_argv_stdin_and_registers_tool(monkeypatch) -> None:
    from types import SimpleNamespace

    plugin = _load_review_plugin(monkeypatch)
    sha = "a" * 40
    body = "Review $(touch /tmp/unsafe)\n```sh\nexit\n```"
    runner, calls = _fake_gh(sha)
    monkeypatch.setattr(plugin.subprocess, "run", runner)
    registered = []
    plugin.register(SimpleNamespace(register_tool=lambda **kwargs: registered.append(kwargs)))
    assert {entry["name"] for entry in registered} == {"github_review_post", "github_pr_view", "github_pr_diff"}
    assert {entry["toolset"] for entry in registered} == {"secretary_github_review"}
    handler = next(entry["handler"] for entry in registered if entry["name"] == "github_review_post")
    result = json.loads(handler({"repo": "octo/hello.world", "number": 7, "head_sha": sha, "body": body}))
    assert result["status"] == "posted"
    assert calls[0][0] == ["gh", "pr", "view", "7", "--repo", "octo/hello.world", "--json", "headRefOid,state,isDraft"]
    assert calls[1][0] == ["gh", "api", "--paginate", "repos/octo/hello.world/pulls/7/reviews?per_page=100"]
    assert calls[2][0] == ["gh", "pr", "review", "7", "--repo", "octo/hello.world", "--comment", "--body-file", "-"]
    assert calls[2][1]["input"] == body + "\n\n<!-- oci-hermes-review sha=" + sha + " -->"
    for _, kwargs in calls:
        assert kwargs.get("shell", False) is False
        assert kwargs["timeout"] > 0
    calls.clear()
    from runtime.github_review import write_pending_ledger

    write_pending_ledger([{"repository": "octo/hello.world", "number": 7, "head_sha": sha}])
    handler({"repo": "octo/hello.world", "number": 7, "head_sha": sha, "body": body + "\n\n<!-- oci-hermes-review sha=" + sha + " -->"})
    assert calls[2][1]["input"].count("<!-- oci-hermes-review") == 1


@pytest.mark.parametrize(
    ("view", "reason"),
    [({"state": "CLOSED"}, "not_open"), ({"state": "MERGED"}, "not_open"), ({"draft": True}, "draft")],
)
def test_review_post_skips_ineligible_pull_requests(monkeypatch, view, reason) -> None:
    # A prompt-injected PR can steer the reviewer at another PR; the posting
    # boundary re-applies the pending-set rules itself.
    plugin = _load_review_plugin(monkeypatch)
    runner, calls = _fake_gh("a" * 40, **view)
    monkeypatch.setattr(plugin.subprocess, "run", runner)
    args = {"repo": "octo/hello.world", "number": 7, "head_sha": "a" * 40, "body": "review"}
    assert json.loads(plugin.github_review_post(args)) == {"status": "skipped", "reason": reason}
    assert all(argv[1:3] != ["pr", "review"] for argv, _ in calls)


def test_review_post_skips_a_head_already_reviewed_by_the_trusted_login(monkeypatch) -> None:
    plugin = _load_review_plugin(monkeypatch)
    sha = "a" * 40
    marker = "<!-- oci-hermes-review sha=" + sha + " -->"
    runner, calls = _fake_gh(sha, reviews=[{"user": {"login": "oci-hermes-bot"}, "body": "old\n" + marker}])
    monkeypatch.setattr(plugin.subprocess, "run", runner)
    args = {"repo": "octo/hello.world", "number": 7, "head_sha": sha, "body": "review"}
    assert json.loads(plugin.github_review_post(args)) == {"status": "skipped", "reason": "already_reviewed"}
    assert all(argv[1:3] != ["pr", "review"] for argv, _ in calls)


def test_review_post_ignores_markers_from_untrusted_logins(monkeypatch) -> None:
    plugin = _load_review_plugin(monkeypatch)
    sha = "a" * 40
    marker = "<!-- oci-hermes-review sha=" + sha + " -->"
    runner, _calls = _fake_gh(sha, reviews=[{"user": {"login": "attacker"}, "body": marker}])
    monkeypatch.setattr(plugin.subprocess, "run", runner)
    args = {"repo": "octo/hello.world", "number": 7, "head_sha": sha, "body": "review"}
    assert json.loads(plugin.github_review_post(args))["status"] == "posted"


def test_review_post_only_targets_prs_from_this_runs_pending_ledger(monkeypatch) -> None:
    # Prompt-injected PR text could steer findings to another open, unreviewed
    # PR; posts are bound to what the pre-run script actually listed.
    plugin = _load_review_plugin(
        monkeypatch, pending=[{"repository": "octo/hello.world", "number": 7, "head_sha": "a" * 40}]
    )
    runner, calls = _fake_gh("a" * 40)
    monkeypatch.setattr(plugin.subprocess, "run", runner)
    for number, sha in ((8, "a" * 40), (7, "b" * 40)):
        args = {"repo": "octo/hello.world", "number": number, "head_sha": sha, "body": "review"}
        assert json.loads(plugin.github_review_post(args)) == {"status": "skipped", "reason": "not_pending"}
    assert calls == []


def test_review_post_consumes_its_pending_entry(monkeypatch) -> None:
    plugin = _load_review_plugin(monkeypatch)
    runner, _calls = _fake_gh("a" * 40)
    monkeypatch.setattr(plugin.subprocess, "run", runner)
    args = {"repo": "octo/hello.world", "number": 7, "head_sha": "a" * 40, "body": "review"}
    assert json.loads(plugin.github_review_post(args))["status"] == "posted"
    assert json.loads(plugin.github_review_post(args)) == {"status": "skipped", "reason": "not_pending"}


def test_pre_run_main_writes_the_pending_ledger(monkeypatch, tmp_path: Path, capsys) -> None:
    from runtime import github_review

    ledger = tmp_path / "pending.json"
    monkeypatch.setenv(github_review.PENDING_LEDGER_ENV, str(ledger))
    item = {"repository": "octo/hello.world", "number": 7, "head_sha": "a" * 40, "title": "t"}
    monkeypatch.setattr(github_review, "list_pending_reviews", lambda _config: [item])
    monkeypatch.setattr(github_review, "load_github_review_config", lambda _path=None: _valid())
    assert github_review.main([]) == 0
    assert json.loads(capsys.readouterr().out) == {"pending": [item]}
    assert github_review.pending_ledger_contains("octo/hello.world", 7, "a" * 40)


@pytest.mark.parametrize("override", [
    {"repo": "untrusted/repo"}, {"number": 0}, {"number": True}, {"number": "7"},
    {"head_sha": "bad"}, {"head_sha": "g" * 40}, {"body": None}, {"approve": True},
    # Marker-only posts would mark the head SHA reviewed with no review text.
    {"body": ""}, {"body": "  \n"}, {"body": "<!-- oci-hermes-review sha=" + "a" * 40 + " -->"},
])
def test_review_post_rejects_invalid_inputs_before_subprocess(monkeypatch, override) -> None:
    plugin = _load_review_plugin(monkeypatch)
    monkeypatch.setattr(plugin.subprocess, "run", lambda *a, **k: pytest.fail("invalid request executed gh"))
    args = {"repo": "octo/hello.world", "number": 7, "head_sha": "a" * 40, "body": "review"}
    result = json.loads(plugin.github_review_post({**args, **override}))
    assert "error" in result


def test_review_post_skips_changed_head_and_redacts_errors(monkeypatch) -> None:
    from types import SimpleNamespace

    plugin = _load_review_plugin(monkeypatch)
    calls = []
    args = {"repo": "octo/hello.world", "number": 7, "head_sha": "a" * 40, "body": "review"}

    def changed(argv, **kwargs):
        calls.append(argv)
        out = json.dumps({"headRefOid": "b" * 40, "state": "OPEN", "isDraft": False})
        return SimpleNamespace(returncode=0, stdout=out, stderr="")

    monkeypatch.setattr(plugin.subprocess, "run", changed)
    assert json.loads(plugin.github_review_post(args))["status"] == "skipped"
    assert len(calls) == 1
    token = "github_pat_very_secret_token_123456789"
    monkeypatch.setenv("GH_TOKEN", token)
    monkeypatch.setattr(plugin.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="GH_TOKEN=" + token))
    error = plugin.github_review_post(args)
    assert "error" in json.loads(error)
    assert token not in error


def test_review_post_normalizes_hex_sha_and_redacts_post_failures(monkeypatch) -> None:
    from types import SimpleNamespace

    plugin = _load_review_plugin(monkeypatch)
    token = "opaque-token-from-environment"
    monkeypatch.setenv("GH_TOKEN", token)
    runner, calls = _fake_gh("a" * 40, post_rc=1, post_stderr="failed " + token)
    monkeypatch.setattr(plugin.subprocess, "run", runner)
    result = plugin.github_review_post({"repo": "octo/hello.world", "number": 1, "head_sha": "A" * 40, "body": "review"})
    assert len(calls) == 3
    assert "sha=" + "a" * 40 in calls[2][1]["input"]
    assert "error" in json.loads(result)
    assert token not in result


@pytest.mark.parametrize("stdout", ["[]", "null", "not-json", '{}', '{"headRefOid":"bad"}'])
def test_review_post_fails_closed_on_bad_head_response(monkeypatch, stdout) -> None:
    from types import SimpleNamespace

    plugin = _load_review_plugin(monkeypatch)
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(plugin.subprocess, "run", runner)
    result = plugin.github_review_post({"repo": "octo/hello.world", "number": 1, "head_sha": "a" * 40, "body": "review"})
    assert "error" in json.loads(result)
    assert len(calls) == 1


def test_review_post_timeout_never_echoes_subprocess_exception(monkeypatch) -> None:
    import subprocess

    plugin = _load_review_plugin(monkeypatch)
    def runner(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 60, stderr="secret-error-output")
    monkeypatch.setattr(plugin.subprocess, "run", runner)
    result = plugin.github_review_post({"repo": "octo/hello.world", "number": 1, "head_sha": "a" * 40, "body": "review"})
    assert "error" in json.loads(result)
    assert "secret-error-output" not in result


def test_pr_read_tools_use_fixed_argv(monkeypatch) -> None:
    from types import SimpleNamespace

    plugin = _load_review_plugin(monkeypatch)
    calls = []
    view = {"number": 7, "title": "t", "body": "b", "headRefOid": "a" * 40,
            "baseRefName": "main", "author": {"login": "x"}}

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        out = json.dumps(view) if argv[2] == "view" else "diff --git a/x b/x\n"
        return SimpleNamespace(returncode=0, stdout=out, stderr="")

    monkeypatch.setattr(plugin.subprocess, "run", runner)
    args = {"repo": "octo/hello.world", "number": 7}
    assert json.loads(plugin.github_pr_view(args)) == view
    assert json.loads(plugin.github_pr_diff(args)) == {"diff": "diff --git a/x b/x\n", "truncated": False}
    assert calls[0][0] == [
        "gh", "pr", "view", "7", "--repo", "octo/hello.world",
        "--json", "number,title,body,headRefOid,baseRefName,author",
    ]
    assert calls[1][0] == ["gh", "pr", "diff", "7", "--repo", "octo/hello.world"]
    for _, kwargs in calls:
        assert kwargs.get("shell", False) is False
        assert kwargs["timeout"] > 0


def test_pr_read_tools_reject_unlisted_repos_and_extra_args(monkeypatch) -> None:
    plugin = _load_review_plugin(monkeypatch)
    calls = []
    monkeypatch.setattr(plugin.subprocess, "run", lambda *a, **k: calls.append(a))
    for tool in (plugin.github_pr_view, plugin.github_pr_diff):
        for bad in (
            {"repo": "evil/repo", "number": 7},
            {"repo": "octo/hello.world", "number": "7"},
            {"repo": "octo/hello.world", "number": 0},
            {"repo": "octo/hello.world", "number": 7, "extra": "--method=POST"},
        ):
            assert "error" in json.loads(tool(bad))
    assert calls == []


def test_pr_diff_is_size_capped_and_errors_are_redacted(monkeypatch) -> None:
    from types import SimpleNamespace

    plugin = _load_review_plugin(monkeypatch)
    monkeypatch.setenv("GH_TOKEN", "ghp_secretvalue123")
    big = "x" * (plugin.MAX_DIFF_CHARS + 10)
    monkeypatch.setattr(
        plugin.subprocess, "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout=big, stderr=""),
    )
    result = json.loads(plugin.github_pr_diff({"repo": "octo/hello.world", "number": 7}))
    assert result["truncated"] is True and len(result["diff"]) == plugin.MAX_DIFF_CHARS
    monkeypatch.setattr(
        plugin.subprocess, "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="bad ghp_secretvalue123"),
    )
    error = plugin.github_pr_view({"repo": "octo/hello.world", "number": 7})
    assert "ghp_secretvalue123" not in error and "error" in json.loads(error)
