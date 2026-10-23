"""Reviewer-only, fixed-argv GitHub PR reads and comment review posting."""
from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any

from tools.registry import tool_error, tool_result
from runtime.github_review import (
    gh_json,
    build_review_body,
    consume_pending_entry,
    has_review_marker,
    load_github_review_config,
    pending_ledger_contains,
    validate_github_review_config,
)
from runtime.redact import redact_text

_MARKER_RE = re.compile(r"<!--\s*oci-hermes-review\s+sha=[0-9a-fA-F]*\s*-->")

SCHEMA = {
    "name": "github_review_post",
    "description": "Post a comment-only review to an allowlisted PR after rechecking its head SHA.",
    "parameters": {
        "type": "object",
        "properties": {
            "repo": {"type": "string"},
            "number": {"type": "integer", "minimum": 1},
            "head_sha": {"type": "string", "pattern": "^[0-9a-fA-F]{40}$"},
            "body": {"type": "string"},
        },
        "required": ["repo", "number", "head_sha", "body"],
        "additionalProperties": False,
    },
}

MAX_DIFF_CHARS = 200_000
_VIEW_FIELDS = "number,title,body,headRefOid,baseRefName,author"
_PR_PARAMETERS = {
    "type": "object",
    "properties": {"repo": {"type": "string"}, "number": {"type": "integer", "minimum": 1}},
    "required": ["repo", "number"],
    "additionalProperties": False,
}
VIEW_SCHEMA = {
    "name": "github_pr_view",
    "description": "Read the metadata (title, body, head SHA, base, author) of an allowlisted PR.",
    "parameters": _PR_PARAMETERS,
}
DIFF_SCHEMA = {
    "name": "github_pr_diff",
    "description": "Read the unified diff of an allowlisted PR (size-capped).",
    "parameters": _PR_PARAMETERS,
}


def _safe_error(text: str) -> str:
    token = os.environ.get("GH_TOKEN", "")
    if token:
        text = text.replace(token, "[REDACTED]")
    return redact_text(text)


def github_review_post(args: dict[str, Any], **kwargs: Any) -> str:
    try:
        if not isinstance(args, dict) or set(args) != {"repo", "number", "head_sha", "body"}:
            raise ValueError("only repo, number, head_sha and body are allowed")
        config = validate_github_review_config(load_github_review_config())
        repo, number, sha, body = (args[key] for key in ("repo", "number", "head_sha", "body"))
        if not isinstance(repo, str) or repo not in config["repositories"]:
            raise ValueError("repository is not allowlisted")
        if type(number) is not int or number <= 0:
            raise ValueError("number must be a positive integer")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
            raise ValueError("head_sha must be 40 hex characters")
        sha = sha.lower()
        if not isinstance(body, str):
            raise ValueError("body must be text")
        # A marker-only post would mark this head reviewed with no review text.
        if not _MARKER_RE.sub("", body).strip():
            raise ValueError("body must contain review text")
        # Prompt-injected PR text can steer the reviewer at another PR: only post
        # to what this run's pre-run script listed, then re-apply its rules
        # (overlapping runs can race).
        if not pending_ledger_contains(repo, number, sha):
            return tool_result({"status": "skipped", "reason": "not_pending"})
        current = _gh_read(["gh", "pr", "view", str(number), "--repo", repo, "--json", "headRefOid,state,isDraft"])
        if current.returncode:
            return tool_error(_safe_error(current.stderr), status="error", success=False)
        document = json.loads(current.stdout)
        if not isinstance(document, dict):
            raise ValueError("gh returned invalid head response")
        head = document.get("headRefOid")
        if not isinstance(head, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", head):
            raise ValueError("gh returned invalid head SHA")
        if not isinstance(document.get("state"), str) or not isinstance(document.get("isDraft"), bool):
            raise ValueError("gh returned invalid pull request state")
        if document["state"] != "OPEN":
            return tool_result({"status": "skipped", "reason": "not_open"})
        if document["isDraft"]:
            return tool_result({"status": "skipped", "reason": "draft"})
        if head.lower() != sha.lower():
            return tool_result({"status": "skipped", "reason": "head_changed"})
        listed = _gh_read(["gh", "api", "--paginate", f"repos/{repo}/pulls/{number}/reviews?per_page=100"])
        if listed.returncode:
            return tool_error(_safe_error(listed.stderr), status="error", success=False)
        reviews = gh_json(lambda _argv: listed.stdout, [])
        if has_review_marker(reviews, sha, reviewer_login=config["reviewer_login"]):
            return tool_result({"status": "skipped", "reason": "already_reviewed"})
        posted = subprocess.run(
            ["gh", "pr", "review", str(number), "--repo", repo, "--comment", "--body-file", "-"],
            input=build_review_body(body, sha), capture_output=True, text=True,
            timeout=60, shell=False,
        )
        if posted.returncode:
            return tool_error(_safe_error(posted.stderr), status="error", success=False)
        consume_pending_entry(repo, number, sha)
        return tool_result({"status": "posted"})
    except (ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
        # Never stringify subprocess exceptions: they can contain input or secrets.
        return tool_error("review posting failed: " + type(exc).__name__, status="error", success=False)


def _pr_target(args: Any) -> tuple[str, int]:
    if not isinstance(args, dict) or set(args) != {"repo", "number"}:
        raise ValueError("only repo and number are allowed")
    config = validate_github_review_config(load_github_review_config())
    repo, number = args["repo"], args["number"]
    if not isinstance(repo, str) or repo not in config["repositories"]:
        raise ValueError("repository is not allowlisted")
    if type(number) is not int or number <= 0:
        raise ValueError("number must be a positive integer")
    return repo, number


def _gh_read(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=60, shell=False)


def github_pr_view(args: dict[str, Any], **kwargs: Any) -> str:
    try:
        repo, number = _pr_target(args)
        result = _gh_read(["gh", "pr", "view", str(number), "--repo", repo, "--json", _VIEW_FIELDS])
        if result.returncode:
            return tool_error(_safe_error(result.stderr), status="error", success=False)
        document = json.loads(result.stdout)
        if not isinstance(document, dict):
            raise ValueError("gh returned invalid view response")
        return tool_result(document)
    except (ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
        return tool_error("pr view failed: " + type(exc).__name__, status="error", success=False)


def github_pr_diff(args: dict[str, Any], **kwargs: Any) -> str:
    try:
        repo, number = _pr_target(args)
        result = _gh_read(["gh", "pr", "diff", str(number), "--repo", repo])
        if result.returncode:
            return tool_error(_safe_error(result.stderr), status="error", success=False)
        diff = result.stdout
        return tool_result({"diff": diff[:MAX_DIFF_CHARS], "truncated": len(diff) > MAX_DIFF_CHARS})
    except (ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
        return tool_error("pr diff failed: " + type(exc).__name__, status="error", success=False)


def register(ctx) -> None:
    ctx.register_tool(name="github_review_post", toolset="secretary_github_review", schema=SCHEMA, handler=github_review_post)
    ctx.register_tool(name="github_pr_view", toolset="secretary_github_review", schema=VIEW_SCHEMA, handler=github_pr_view)
    ctx.register_tool(name="github_pr_diff", toolset="secretary_github_review", schema=DIFF_SCHEMA, handler=github_pr_diff)
