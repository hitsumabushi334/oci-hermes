"""Loader/validator for config/github_review.yml and Hermes CLI argv builders.

The automatic GitHub PR review uses only standard Hermes features (Cron + the
``github-pr-review`` Skill). This module validates the allowlist/schedule and
renders the *argv lists* used to register the Cron job (poll mode) or the
Webhook subscription (webhook mode, documentation only). No token is ever read,
rendered or embedded: ``GH_TOKEN`` lives only in the secret store.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "github_review.yml"
REVIEWER_PROFILE = "reviewer"
SKILL_NAME = "github-pr-review"
JOB_NAME = "github-pr-review"
MODES = frozenset({"poll", "webhook"})
DELIVER_TARGETS = frozenset({"discord", "log"})
ALLOWED_KEYS = frozenset(
    {"schema_version", "repositories", "mode", "poll_schedule", "deliver", "discord_route"}
)
REQUIRED_KEYS = ALLOWED_KEYS
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
ROUTE_RE = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
CRON_FIELD_RE = re.compile(r"^[0-9*/,\-A-Za-z?LW#]+$")
WEBHOOK_CHAT_ID_PLACEHOLDER = "<discord-chat-id>"
WEBHOOK_SECRET_PLACEHOLDER = "<webhook-secret-from-secret-store>"


def validate_github_review_config(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return a validated copy of the config or raise ``ValueError`` (fail closed)."""
    if not isinstance(document, Mapping):
        raise ValueError("github_review.yml must be a mapping")
    unknown = sorted(str(key) for key in document if key not in ALLOWED_KEYS)
    if unknown:
        raise ValueError(f"github_review.yml has unknown keys: {unknown}")
    missing = sorted(REQUIRED_KEYS - set(document))
    if missing:
        raise ValueError(f"github_review.yml is missing keys: {missing}")
    if document["schema_version"] != 1:
        raise ValueError("github_review.yml schema_version must equal 1")

    repositories = document["repositories"]
    if not isinstance(repositories, list) or not repositories:
        raise ValueError("github_review.yml repositories must be a non-empty list")
    for repo in repositories:
        if not isinstance(repo, str) or not REPOSITORY_RE.fullmatch(repo):
            raise ValueError(f"github_review.yml repository is not <owner>/<repo>: {repo!r}")
    if len(set(repositories)) != len(repositories):
        raise ValueError("github_review.yml repositories must not contain duplicates")

    mode = document["mode"]
    if mode not in MODES:
        raise ValueError(f"github_review.yml mode must be one of {sorted(MODES)}")

    schedule = document["poll_schedule"]
    if not isinstance(schedule, str) or not schedule.strip():
        raise ValueError("github_review.yml poll_schedule must be a non-empty cron string")
    fields = schedule.split()
    if len(fields) != 5 or any(not CRON_FIELD_RE.fullmatch(field) for field in fields):
        raise ValueError("github_review.yml poll_schedule must be a 5-field cron expression")

    if document["deliver"] not in DELIVER_TARGETS:
        raise ValueError(f"github_review.yml deliver must be one of {sorted(DELIVER_TARGETS)}")
    route = document["discord_route"]
    if not isinstance(route, str) or not ROUTE_RE.fullmatch(route):
        raise ValueError("github_review.yml discord_route must be a safe route name")

    return {
        "schema_version": 1,
        "repositories": list(repositories),
        "mode": mode,
        "poll_schedule": " ".join(fields),
        "deliver": document["deliver"],
        "discord_route": route,
    }


def load_github_review_config(path: str | Path | None = None) -> dict[str, Any]:
    """Load and validate config/github_review.yml."""
    target = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    with target.open("r", encoding="utf-8") as stream:
        document = yaml.safe_load(stream)
    return validate_github_review_config(document)


def build_review_prompt(config: Mapping[str, Any]) -> str:
    """Prompt for the Cron job / webhook; names only allowlisted repositories."""
    repositories = ", ".join(config["repositories"])
    return (
        f"Use the {SKILL_NAME} skill. Review open pull requests ONLY in these "
        f"allowlisted repositories: {repositories} ; no others. "
        "Skip any pull request whose current head SHA already has an oci-hermes-review marker. "
        "Post review comments only; never merge, push, approve or request changes. "
        "Finish with a short summary of the pull requests reviewed and skipped."
    )


def build_cron_argv(config: Mapping[str, Any]) -> list[str]:
    """argv for ``hermes cron create`` (poll mode). Contains no credentials."""
    return [
        "hermes",
        "-p",
        REVIEWER_PROFILE,
        "cron",
        "create",
        str(config["poll_schedule"]),
        build_review_prompt(config),
        "--name",
        JOB_NAME,
        "--deliver",
        str(config["deliver"]),
        "--skill",
        SKILL_NAME,
    ]


def build_webhook_subscribe_argv(config: Mapping[str, Any]) -> list[str]:
    """argv for ``hermes webhook subscribe`` (documentation only; operator supplies secrets)."""
    return [
        "hermes",
        "webhook",
        "subscribe",
        JOB_NAME,
        "--prompt",
        build_review_prompt(config),
        "--events",
        "pull_request",
        "--skills",
        SKILL_NAME,
        "--deliver",
        str(config["deliver"]),
        "--deliver-chat-id",
        WEBHOOK_CHAT_ID_PLACEHOLDER,
        "--route-profile",
        REVIEWER_PROFILE,
        "--secret",
        WEBHOOK_SECRET_PLACEHOLDER,
    ]
