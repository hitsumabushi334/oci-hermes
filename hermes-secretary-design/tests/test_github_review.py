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
    assert set(policy["allow"]) <= {"secretary_current_datetime", "secretary_github_cli"}
    assert "terminal" not in toolsets["toolset_catalog"]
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


def test_reviewer_profile_renders_terminal_only_for_reviewer(tmp_path: Path) -> None:
    from runtime.config import RuntimeSettings, render_profile_configs

    rendered = render_profile_configs(
        RuntimeSettings(
            discord_guild_id="guild-1",
            general_channel_id="general-1",
            calendar_channel_id="calendar-1",
        )
    )
    assert "terminal" in rendered["reviewer"]["toolsets"]
    assert "secretary_github_cli" not in rendered["reviewer"]["toolsets"]
    for profile_id, config in rendered.items():
        if profile_id != "reviewer":
            assert "terminal" not in config["toolsets"], profile_id


def test_reviewer_excluded_from_supermemory_auto_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SECRETARY_INSTALL_SUPERMEMORY", "1")
    memory = _yaml("config/memory.yml")
    assert "reviewer" in memory["auto_capture_denied_profiles"]
    from runtime.config import load_profiles_doc, supermemory_profile_settings

    settings = supermemory_profile_settings("reviewer", memory, load_profiles_doc())
    assert settings is not None and settings["auto_capture"] is False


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
    for command in (
        "gh pr list",
        "gh pr view",
        "gh pr diff",
        'gh api --paginate "repos/{owner}/{repo}/pulls/{number}/reviews?per_page=100"',
        "gh pr review <number> --comment --repo {owner}/{repo} --body-file - <<'HERMES_REVIEW_EOF'",
    ):
        assert command in text
    # The body travels on stdin of that single command; no temp file is written.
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
