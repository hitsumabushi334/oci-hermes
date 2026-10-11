"""Reviewer-only, fixed-argv GitHub comment review posting."""
from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any

from tools.registry import tool_error, tool_result
from runtime.github_review import build_review_body, load_github_review_config, validate_github_review_config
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
        current = subprocess.run(
            ["gh", "pr", "view", str(number), "--repo", repo, "--json", "headRefOid"],
            capture_output=True, text=True, timeout=60, shell=False,
        )
        if current.returncode:
            return tool_error(_safe_error(current.stderr), status="error", success=False)
        document = json.loads(current.stdout)
        if not isinstance(document, dict):
            raise ValueError("gh returned invalid head response")
        head = document.get("headRefOid")
        if not isinstance(head, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", head):
            raise ValueError("gh returned invalid head SHA")
        if head.lower() != sha.lower():
            return tool_result({"status": "skipped", "reason": "head_changed"})
        posted = subprocess.run(
            ["gh", "pr", "review", str(number), "--repo", repo, "--comment", "--body-file", "-"],
            input=build_review_body(body, sha), capture_output=True, text=True,
            timeout=60, shell=False,
        )
        if posted.returncode:
            return tool_error(_safe_error(posted.stderr), status="error", success=False)
        return tool_result({"status": "posted"})
    except (ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
        # Never stringify subprocess exceptions: they can contain input or secrets.
        return tool_error("review posting failed: " + type(exc).__name__, status="error", success=False)


def register(ctx) -> None:
    ctx.register_tool(name="github_review_post", toolset="secretary_github_review", schema=SCHEMA, handler=github_review_post)
