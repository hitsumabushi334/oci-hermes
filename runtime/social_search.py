"""Pure argv builders and output parser for read-only opencli X / Reddit tools."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

MAX_QUERY_CHARS = 500
MAX_VALUE_CHARS = 2000
MAX_COMMENT_ROWS = 200
MAX_OUTPUT_CHARS = 1_000_000
MAX_ERROR_FIELD_CHARS = 250

X_FILTERS = ("top", "live")
REDDIT_SEARCH_SORTS = ("relevance", "hot", "top", "new", "comments")
REDDIT_TIMES = ("hour", "day", "week", "month", "year", "all")
REDDIT_COMMENT_SORTS = ("best", "top", "new", "controversial", "old", "qa")

_SUBREDDIT = re.compile(r"^[A-Za-z0-9_]{2,21}$")
_TWEET = re.compile(r"^(?:\d{1,25}|https://(?:x|twitter)\.com/[A-Za-z0-9_]{1,15}/status/\d{1,25})$")
_REDDIT_POST = re.compile(
    r"^(?:[a-z0-9]{1,12}|https://(?:www\.|old\.)?reddit\.com/r/[A-Za-z0-9_]{2,21}/comments/[a-z0-9]{1,12}(?:/[A-Za-z0-9_%-]*)?/?)$"
)


class SocialSearchError(ValueError):
    """Raised when tool arguments or opencli output are not acceptable."""


@dataclass(frozen=True)
class OpencliCall:
    argv: list[str]
    max_rows: int


def _choice(args: Mapping[str, Any], key: str, choices: tuple[str, ...], default: str) -> str:
    value = args.get(key)
    if value is None:
        return default
    if value not in choices:
        raise SocialSearchError(f"{key} must be one of {list(choices)}")
    return value


def _int(args: Mapping[str, Any], key: str, *, default: int, maximum: int) -> int:
    value = args.get(key)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise SocialSearchError(f"{key} must be an integer")
    return max(1, min(maximum, value))


def _query(args: Mapping[str, Any]) -> str:
    value = args.get("query")
    if not isinstance(value, str):
        raise SocialSearchError("query must be a string")
    query = value.strip()
    if not query:
        raise SocialSearchError("query must not be empty")
    if len(query) > MAX_QUERY_CHARS:
        raise SocialSearchError(f"query must be at most {MAX_QUERY_CHARS} characters")
    if "\r" in query or "\n" in query:
        raise SocialSearchError("query must be a single line")
    if query.startswith("-"):
        raise SocialSearchError("query must not start with '-'")
    return query


def _ref(args: Mapping[str, Any], key: str, pattern: re.Pattern[str], example: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise SocialSearchError(f"{key} must be {example}")
    return value


def _x_search(bin_: str, args: Mapping[str, Any]) -> OpencliCall:
    limit = _int(args, "limit", default=15, maximum=25)
    argv = [bin_, "twitter", "search", _query(args), "--filter", _choice(args, "filter", X_FILTERS, "top"),
            "--limit", str(limit)]
    return OpencliCall(argv, limit)


def _x_thread(bin_: str, args: Mapping[str, Any]) -> OpencliCall:
    tweet = _ref(args, "tweet", _TWEET, "a numeric tweet id or an https://x.com/<user>/status/<id> URL")
    limit = _int(args, "limit", default=30, maximum=100)
    return OpencliCall([bin_, "twitter", "thread", tweet, "--limit", str(limit)], limit)


def _reddit_search(bin_: str, args: Mapping[str, Any]) -> OpencliCall:
    argv = [bin_, "reddit", "search", _query(args)]
    subreddit = args.get("subreddit")
    if subreddit is not None:
        if not isinstance(subreddit, str) or not _SUBREDDIT.fullmatch(subreddit):
            raise SocialSearchError("subreddit must be a bare name such as LocalLLaMA")
        argv += ["--subreddit", subreddit]
    limit = _int(args, "limit", default=15, maximum=25)
    argv += [
        "--sort", _choice(args, "sort", REDDIT_SEARCH_SORTS, "relevance"),
        "--time", _choice(args, "time", REDDIT_TIMES, "all"),
        "--limit", str(limit),
    ]
    return OpencliCall(argv, limit)


def _reddit_comments(bin_: str, args: Mapping[str, Any]) -> OpencliCall:
    # `reddit read`, never `reddit comment`: the latter posts a comment.
    post = _ref(args, "post", _REDDIT_POST, "a Reddit post id or an https://www.reddit.com/r/<sub>/comments/<id>/ URL")
    argv = [
        bin_, "reddit", "read", post,
        "--sort", _choice(args, "sort", REDDIT_COMMENT_SORTS, "best"),
        "--limit", str(_int(args, "limit", default=20, maximum=50)),
        "--depth", str(_int(args, "depth", default=2, maximum=4)),
        "--replies", str(_int(args, "replies", default=5, maximum=10)),
    ]
    return OpencliCall(argv, MAX_COMMENT_ROWS)


_BUILDERS: dict[str, Callable[[str, Mapping[str, Any]], OpencliCall]] = {
    "x_search": _x_search,
    "x_thread": _x_thread,
    "reddit_search": _reddit_search,
    "reddit_comments": _reddit_comments,
}
TOOL_NAMES = tuple(_BUILDERS)


def build_opencli_call(opencli_bin: str, tool: str, args: Mapping[str, Any]) -> OpencliCall:
    builder = _BUILDERS.get(tool)
    if builder is None:
        raise SocialSearchError(f"unknown tool {tool!r}")
    call = builder(opencli_bin, args)
    return OpencliCall([*call.argv, "-f", "json"], call.max_rows)


def _clip(value: Any) -> Any:
    if isinstance(value, str):
        return value[:MAX_VALUE_CHARS]
    if isinstance(value, list):
        return [_clip(item) for item in value]
    if isinstance(value, dict):
        return {key: _clip(item) for key, item in value.items()}
    return value


def _failure_text(error: Any) -> str:
    if not isinstance(error, dict):
        return "opencli reported a failure"
    # Clip per field so a long message never pushes out the recovery hint.
    parts = [error[key][:MAX_ERROR_FIELD_CHARS] for key in ("code", "message", "hint") if isinstance(error.get(key), str)]
    return ": ".join(parts) or "opencli reported a failure"


def opencli_failure(stdout: str) -> str | None:
    """The `{"ok": false, "error": {...}}` text opencli prints on stdout, if that is what it printed."""
    try:
        envelope = json.loads(stdout) if len(stdout) <= MAX_OUTPUT_CHARS else None
    except json.JSONDecodeError:
        return None
    if isinstance(envelope, dict) and envelope.get("ok") is False:
        return _failure_text(envelope.get("error"))
    return None


def parse_opencli_output(stdout: str, *, limit: int) -> list[dict[str, Any]]:
    """Rows from opencli 2.0.2 `-f json`, which wraps every result as `{"ok": true, "data": ...}`."""
    if len(stdout) > MAX_OUTPUT_CHARS:
        raise SocialSearchError(f"opencli output exceeds {MAX_OUTPUT_CHARS} characters")
    try:
        envelope = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise SocialSearchError("opencli output is not JSON") from exc
    if not isinstance(envelope, dict) or not isinstance(envelope.get("ok"), bool):
        raise SocialSearchError("opencli output is not an {ok, data} envelope")
    if envelope["ok"] is False:
        raise SocialSearchError(_failure_text(envelope.get("error")))
    rows = envelope.get("data")
    if rows is None:
        return []
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise SocialSearchError("opencli data must be a list of objects")
    return [_clip(row) for row in rows[:limit]]
