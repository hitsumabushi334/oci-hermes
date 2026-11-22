"""Loader/validator for config/github_review.yml and Hermes CLI argv builders.

The automatic GitHub PR review uses only standard Hermes features (Cron + the
``github-pr-review`` Skill). This module validates the allowlist/schedule and
renders the *argv lists* used to register the Cron job (poll mode) or the
Webhook subscription (webhook mode, documentation only). No token is ever read,
rendered or embedded: ``GH_TOKEN`` lives only in the secret store.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "github_review.yml"
DEFAULT_ROUTES_PATH = Path(__file__).resolve().parents[1] / "config" / "discord-routes.yml"
REVIEWER_PROFILE = "reviewer"
SKILL_NAME = "github-pr-review"
JOB_NAME = "github-pr-review"
# Relative to the reviewer profile's scripts/ dir (Hermes rejects other paths).
PENDING_SCRIPT = "github_review_pending.py"
# The pre-run script records the PRs it listed here; github_review_post only
# posts to (and then consumes) an entry of this ledger.
PENDING_LEDGER_ENV = "SECRETARY_GITHUB_REVIEW_LEDGER"
DEFAULT_PENDING_LEDGER = Path("/var/lib/hermes-secretary/github-review/pending.json")
MODES = frozenset({"poll", "webhook"})
DELIVER_TARGETS = frozenset({"discord", "log"})
ALLOWED_KEYS = frozenset(
    {
        "schema_version",
        "repositories",
        "mode",
        "poll_schedule",
        "deliver",
        "discord_route",
        "reviewer_login",
    }
)
REQUIRED_KEYS = ALLOWED_KEYS
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
ROUTE_RE = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
CHANNEL_ID_RE = re.compile(r"^[0-9]{1,30}$")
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
    reviewer_login = document["reviewer_login"]
    if not isinstance(reviewer_login, str) or not LOGIN_RE.fullmatch(reviewer_login):
        raise ValueError("github_review.yml reviewer_login must be a GitHub login")

    return {
        "schema_version": 1,
        "repositories": list(repositories),
        "mode": mode,
        "poll_schedule": " ".join(fields),
        "deliver": document["deliver"],
        "discord_route": route,
        "reviewer_login": reviewer_login,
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
        "The pre-run script output is JSON listing the pull requests whose current head SHA "
        "has no oci-hermes-review marker yet; review only those entries. If that output is "
        "missing or not valid JSON with a pending list, post nothing and report the error. "
        "Post review comments only; never merge, push, approve or request changes. "
        "Finish with a short summary of the pull requests reviewed and skipped."
    )


def _resolve_discord_chat_id(
    route_name: str, routes_path: str | Path | None = None
) -> str:
    """Resolve ``discord_route`` name → numeric chat_id from discord-routes.yml.

    Fail closed: missing file, missing route, disabled route, or non-numeric /
    placeholder chat_id are all rejected. Env-based default routes are not used.
    """
    path = Path(routes_path) if routes_path is not None else DEFAULT_ROUTES_PATH
    if not path.is_file():
        raise ValueError(f"discord-routes.yml is missing: {path}")
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        raise ValueError(f"discord-routes.yml is unreadable: {type(exc).__name__}") from None
    routes = document.get("routes")
    if not isinstance(routes, list):
        raise ValueError("discord-routes.yml has no routes list")
    for entry in routes:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("name") != route_name:
            continue
        if entry.get("enabled", True) is False:
            raise ValueError(f"discord_route {route_name!r} is disabled in discord-routes.yml")
        if entry.get("profile") != REVIEWER_PROFILE:
            raise ValueError(
                f"discord_route {route_name!r} is not bound to the {REVIEWER_PROFILE} profile"
            )
        chat_id = entry.get("chat_id")
        if not isinstance(chat_id, str) or not CHANNEL_ID_RE.fullmatch(chat_id):
            raise ValueError(
                f"discord_route {route_name!r} has no numeric chat_id in discord-routes.yml"
            )
        return chat_id
    raise ValueError(f"discord_route {route_name!r} is not listed in discord-routes.yml")


def _deliver_target(
    config: Mapping[str, Any], *, routes_path: str | Path | None = None
) -> str:
    """Return Hermes ``--deliver`` value; resolve chat_id only when deliver=discord."""
    deliver = str(config["deliver"])
    if deliver != "discord":
        # deliver=log keeps the existing contract: discord_route may be present
        # in config but is not required to resolve for argv construction.
        return deliver
    chat_id = _resolve_discord_chat_id(str(config["discord_route"]), routes_path=routes_path)
    return f"discord:{chat_id}"


def build_cron_argv(
    config: Mapping[str, Any], *, routes_path: str | Path | None = None
) -> list[str]:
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
        _deliver_target(config, routes_path=routes_path),
        "--skill",
        SKILL_NAME,
        "--script",
        PENDING_SCRIPT,
    ]


def build_webhook_subscribe_argv(
    config: Mapping[str, Any], *, routes_path: str | Path | None = None
) -> list[str]:
    """argv for ``hermes webhook subscribe`` (documentation only; operator supplies secrets)."""
    deliver = str(config["deliver"])
    chat_id = WEBHOOK_CHAT_ID_PLACEHOLDER
    if deliver == "discord":
        chat_id = _resolve_discord_chat_id(str(config["discord_route"]), routes_path=routes_path)
        deliver = f"discord:{chat_id}"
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
        deliver,
        "--deliver-chat-id",
        chat_id,
        "--route-profile",
        REVIEWER_PROFILE,
        "--secret",
        WEBHOOK_SECRET_PLACEHOLDER,
        "--script",
        PENDING_SCRIPT,
    ]


# --- Deterministic dedupe -------------------------------------------------
# Whether a head SHA was already reviewed is decided here, not by the model:
# the marker lives in the posted review body on GitHub, so no local state DB.

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MARKER_RE = re.compile(r"<!--\s*oci-hermes-review\s+sha=[^>]*-->")


def review_marker(head_sha: str) -> str:
    """Return the dedupe marker for one full 40-hex head SHA."""
    if not isinstance(head_sha, str) or not SHA_RE.fullmatch(head_sha):
        raise ValueError("head SHA must be a full 40-character lowercase hex string")
    return f"<!-- oci-hermes-review sha={head_sha} -->"


def has_review_marker(
    reviews: list[Mapping[str, Any]],
    head_sha: str,
    *,
    reviewer_login: str,
) -> bool:
    """True when a review from ``reviewer_login`` carries the marker for ``head_sha``."""
    if not isinstance(reviewer_login, str) or not LOGIN_RE.fullmatch(reviewer_login):
        raise ValueError("reviewer_login must be a GitHub login")
    marker = review_marker(head_sha)
    for review in reviews:
        if not isinstance(review, Mapping) or not isinstance(review.get("body"), str):
            continue
        if marker not in review["body"]:
            continue
        user = review.get("user")
        login = user.get("login") if isinstance(user, Mapping) else None
        if login == reviewer_login:
            return True
    return False


def build_review_body(findings: str, head_sha: str) -> str:
    """Review body with exactly one marker (for the current head) at the end."""
    cleaned = MARKER_RE.sub("", str(findings)).rstrip()
    return f"{cleaned}\n\n{review_marker(head_sha)}"


def select_pending_pull_requests(
    pull_requests: list[Mapping[str, Any]],
    reviews_by_number: Mapping[int, list[Mapping[str, Any]]],
    *,
    reviewer_login: str,
) -> list[dict[str, Any]]:
    """Open, non-draft PRs whose current head SHA has no trusted marker yet."""
    pending: list[dict[str, Any]] = []
    for pr in pull_requests:
        if not isinstance(pr, Mapping) or pr.get("isDraft") is not False:
            continue
        number = pr.get("number")
        head_sha = pr.get("headRefOid")
        if not isinstance(number, int) or isinstance(number, bool):
            raise ValueError("pull request number must be an integer")
        if has_review_marker(
            list(reviews_by_number.get(number, [])),
            str(head_sha),
            reviewer_login=reviewer_login,
        ):
            continue
        pending.append({"number": number, "head_sha": head_sha, "title": str(pr.get("title", ""))})
    return pending


def gh_json(runner: Any, argv: list[str]) -> list[Any]:
    """Parse one JSON array, or the concatenated per-page arrays of ``--paginate``."""
    text = runner(argv)
    if not isinstance(text, str):
        raise ValueError("gh returned non-text output")
    decoder = json.JSONDecoder()
    items: list[Any] = []
    index = 0
    pages = 0
    while True:
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            break
        try:
            page, index = decoder.raw_decode(text, index)
        except ValueError as exc:
            raise ValueError("gh returned malformed JSON") from exc
        if not isinstance(page, list):
            raise ValueError("gh returned a non-list JSON document")
        items.extend(page)
        pages += 1
    if pages == 0:
        raise ValueError("gh returned no JSON")
    return items


def _run_gh(argv: list[str]) -> str:
    completed = subprocess.run(
        argv, capture_output=True, text=True, timeout=60, check=True
    )
    return completed.stdout


def list_pending_reviews(
    config: Mapping[str, Any], *, runner: Any = None
) -> list[dict[str, Any]]:
    """List PRs needing review across allowlisted repos using read-only ``gh`` argv."""
    run = runner or _run_gh
    validated = validate_github_review_config(config)
    result: list[dict[str, Any]] = []
    for repo in validated["repositories"]:
        pages = gh_json(
            run,
            ["gh", "api", "--paginate", f"repos/{repo}/pulls?state=open&per_page=100"],
        )
        prs = []
        for pr in pages:
            if not isinstance(pr, Mapping) or not isinstance(pr.get("head"), Mapping):
                raise ValueError("gh returned invalid pull request")
            prs.append({
                "number": pr.get("number"), "headRefOid": pr["head"].get("sha"),
                "isDraft": pr.get("draft"), "title": pr.get("title"),
            })
        reviews: dict[int, list[Mapping[str, Any]]] = {}
        for pr in prs:
            if isinstance(pr, Mapping) and pr.get("isDraft") is False:
                number = pr.get("number")
                if not isinstance(number, int) or isinstance(number, bool):
                    raise ValueError("pull request number must be an integer")
                # Reviews are listed oldest first; read every page so the newest
                # marker is never missed (a miss would re-post every run).
                reviews[number] = gh_json(
                    run,
                    ["gh", "api", "--paginate", f"repos/{repo}/pulls/{number}/reviews?per_page=100"],
                )
        for item in select_pending_pull_requests(
            prs, reviews, reviewer_login=validated["reviewer_login"]
        ):
            result.append({"repository": repo, **item})
    return result


def _pending_ledger_path() -> Path:
    raw = os.environ.get(PENDING_LEDGER_ENV, "").strip()
    return Path(raw) if raw else DEFAULT_PENDING_LEDGER


def _ledger_key(repository: Any, number: Any, head_sha: Any) -> tuple[str, int, str]:
    return (str(repository), int(number), str(head_sha).lower())


def _read_pending_ledger() -> set[tuple[str, int, str]]:
    try:
        entries = json.loads(_pending_ledger_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(entries, list):
        return set()
    keys = set()
    for entry in entries:
        if isinstance(entry, Mapping) and type(entry.get("number")) is int:
            keys.add(_ledger_key(entry.get("repository"), entry["number"], entry.get("head_sha")))
    return keys


def write_pending_ledger(pending: list[Mapping[str, Any]]) -> None:
    """Atomically replace the ledger with this run's pending PRs."""
    path = _pending_ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = [
        {"repository": repo, "number": number, "head_sha": sha}
        for repo, number, sha in sorted(
            _ledger_key(item["repository"], item["number"], item["head_sha"]) for item in pending
        )
    ]
    fd, tmp = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(entries, handle)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def pending_ledger_contains(repository: str, number: int, head_sha: str) -> bool:
    return _ledger_key(repository, number, head_sha) in _read_pending_ledger()


def consume_pending_entry(repository: str, number: int, head_sha: str) -> None:
    remaining = _read_pending_ledger() - {_ledger_key(repository, number, head_sha)}
    write_pending_ledger(
        [{"repository": repo, "number": n, "head_sha": sha} for repo, n, sha in remaining]
    )


def main(argv: list[str] | None = None) -> int:
    """Cron pre-run entrypoint: print pending PRs as JSON for the reviewer prompt."""
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    config = load_github_review_config(args[0] if args else None)
    pending = list_pending_reviews(config)
    write_pending_ledger(pending)
    print(json.dumps({"pending": pending}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
