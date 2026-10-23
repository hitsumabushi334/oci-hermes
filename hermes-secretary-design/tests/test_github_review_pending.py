"""Deterministic head-SHA dedupe for the GitHub PR reviewer (no LLM judgment)."""

from __future__ import annotations

import json

import pytest

from runtime.github_review import (
    build_review_body,
    has_review_marker,
    list_pending_reviews,
    review_marker,
    select_pending_pull_requests,
)

SHA_A = "a" * 40
SHA_B = "b" * 40
REVIEWER = "oci-hermes-bot"
FOREIGN = "pr-author"
CONFIG = {
    "schema_version": 1,
    "repositories": ["octo/repo"],
    "mode": "poll",
    "poll_schedule": "*/15 * * * *",
    "deliver": "discord",
    "discord_route": "reviewer-channel",
    "reviewer_login": REVIEWER,
}


def _review(body: str, login: str | None = REVIEWER) -> dict:
    review: dict = {"body": body}
    if login is not None:
        review["user"] = {"login": login}
    return review


def test_marker_is_exact_and_requires_full_sha() -> None:
    assert review_marker(SHA_A) == f"<!-- oci-hermes-review sha={SHA_A} -->"
    with pytest.raises(ValueError):
        review_marker("abc123")
    with pytest.raises(ValueError):
        review_marker(SHA_A + " -->")


def test_marker_match_ignores_stale_sha() -> None:
    reviews = [_review(f"old review\n{review_marker(SHA_A)}")]
    assert has_review_marker(reviews, SHA_A, reviewer_login=REVIEWER)
    assert not has_review_marker(reviews, SHA_B, reviewer_login=REVIEWER)
    assert not has_review_marker([{"body": None}, {}], SHA_A, reviewer_login=REVIEWER)


def test_marker_from_foreign_login_is_ignored() -> None:
    reviews = [_review(review_marker(SHA_A), login=FOREIGN)]
    assert not has_review_marker(reviews, SHA_A, reviewer_login=REVIEWER)


def test_marker_without_user_login_is_ignored() -> None:
    reviews = [{"body": review_marker(SHA_A)}]
    assert not has_review_marker(reviews, SHA_A, reviewer_login=REVIEWER)


def test_build_review_body_appends_marker_once() -> None:
    body = build_review_body("Looks fine.", SHA_A)
    assert body.endswith(review_marker(SHA_A))
    assert body.count("oci-hermes-review") == 1
    # An attacker-supplied marker inside the findings must not double up.
    again = build_review_body(f"x {review_marker(SHA_B)}", SHA_A)
    assert again.count("oci-hermes-review") == 1
    assert again.endswith(review_marker(SHA_A))


def test_select_pending_skips_drafts_and_already_reviewed_heads() -> None:
    prs = [
        {"number": 1, "headRefOid": SHA_A, "title": "reviewed", "isDraft": False},
        {"number": 2, "headRefOid": SHA_B, "title": "new head", "isDraft": False},
        {"number": 3, "headRefOid": SHA_B, "title": "draft", "isDraft": True},
    ]
    reviews = {
        1: [_review(review_marker(SHA_A))],
        2: [_review(review_marker(SHA_A))],  # stale marker -> still pending
    }
    pending = select_pending_pull_requests(prs, reviews, reviewer_login=REVIEWER)
    assert [item["number"] for item in pending] == [2]
    assert pending[0]["head_sha"] == SHA_B


def test_select_pending_keeps_pr_when_only_foreign_marker_exists() -> None:
    prs = [{"number": 1, "headRefOid": SHA_A, "title": "spoofed", "isDraft": False}]
    reviews = {1: [_review(review_marker(SHA_A), login=FOREIGN)]}
    pending = select_pending_pull_requests(prs, reviews, reviewer_login=REVIEWER)
    assert [item["number"] for item in pending] == [1]


def test_list_pending_uses_fixed_read_only_gh_argv_for_allowlisted_repos() -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str]) -> str:
        calls.append(list(argv))
        if argv[-1] == "repos/octo/repo/pulls?state=open&per_page=100":
            return json.dumps(
                [{"number": 7, "head": {"sha": SHA_A}, "title": "t", "draft": False}]
            )
        if argv[:2] == ["gh", "api"]:
            return json.dumps([])
        raise AssertionError(f"unexpected argv {argv}")

    result = list_pending_reviews(CONFIG, runner=runner)
    assert result == [
        {"repository": "octo/repo", "number": 7, "head_sha": SHA_A, "title": "t"}
    ]
    assert calls[0] == [
        "gh", "api", "--paginate", "repos/octo/repo/pulls?state=open&per_page=100",
    ]
    assert calls[1] == [
        "gh", "api", "--paginate", "repos/octo/repo/pulls/7/reviews?per_page=100"
    ]
    for argv in calls:
        assert not {"-X", "--method", "-f", "-F", "--input"} & set(argv)


def test_marker_on_a_later_review_page_is_found() -> None:
    page1 = json.dumps([_review("older")] * 100)
    page2 = json.dumps([_review(review_marker(SHA_A))])

    def runner(argv: list[str]) -> str:
        if argv[-1] == "repos/octo/repo/pulls?state=open&per_page=100":
            return json.dumps([{"number": 7, "head": {"sha": SHA_A}, "title": "t", "draft": False}])
        # gh api --paginate prints one JSON array per page, concatenated.
        return page1 + "\n" + page2

    assert list_pending_reviews(CONFIG, runner=runner) == []


def test_list_pending_fails_closed_on_malformed_gh_output() -> None:
    with pytest.raises(ValueError):
        list_pending_reviews(CONFIG, runner=lambda argv: "not json")


def test_open_pr_discovery_reads_beyond_200_pull_requests() -> None:
    def runner(argv):
        if argv[-1] == "repos/octo/repo/pulls?state=open&per_page=100":
            pages = [[{"number": n, "head": {"sha": SHA_A}, "draft": False, "title": str(n)} for n in range(start, end)] for start, end in [(1, 101), (101, 201), (201, 202)]]
            return "\n".join(json.dumps(page) for page in pages)
        return "[]"

    result = list_pending_reviews(CONFIG, runner=runner)
    assert len(result) == 201
    assert result[-1]["number"] == 201
