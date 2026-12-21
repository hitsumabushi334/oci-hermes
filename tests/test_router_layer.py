from __future__ import annotations

import time

import pytest
import yaml

from _support import REPO_ROOT, prepend_path

prepend_path(REPO_ROOT)

from router_layer import (  # noqa: E402
    RouterConfig,
    RoutingDecision,
    TypeSafeJevClient,
    decide,
    load_router_config,
)


class _FakeJev:
    def __init__(self, probabilities=None, *, error: Exception | None = None, delay: float = 0.0):
        self.probabilities = probabilities or {}
        self.error = error
        self.delay = delay
        self.calls: list[dict] = []

    def classify(self, *, state, candidates, instructions):
        self.calls.append({"state": state, "candidates": dict(candidates), "instructions": instructions})
        if self.delay:
            time.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return dict(self.probabilities)


def _config(**overrides) -> RouterConfig:
    base = load_router_config()
    values = {**base.__dict__, **overrides}
    return RouterConfig(**values)


def test_shipped_router_config_uses_gemini_with_general_fallback_threshold() -> None:
    config = load_router_config()

    assert config.provider == "gemini"
    assert config.model == "gemini-decision-2"
    assert config.threshold == pytest.approx(0.8)
    assert config.caller_profile == "router"
    assert config.entry_profile == "general"
    assert config.api_key_env == "GEMINI_API_KEY"
    assert 0 < config.timeout_seconds <= 3.0
    assert "general" in config.candidates
    assert {"calendar", "mail", "worker"} <= set(config.candidates)
    assert all(isinstance(text, str) and text.strip() for text in config.candidates.values())


def test_router_candidates_are_policy_approved_targets() -> None:
    """Break caught: Router dispatches to a profile that never allowed it as an initiator."""
    config = load_router_config()
    policy = yaml.safe_load((REPO_ROOT / "policy" / "profiles.yml").read_text(encoding="utf-8"))
    profiles = policy["profiles"]
    callers = yaml.safe_load((REPO_ROOT / "policy" / "callers.yml").read_text(encoding="utf-8"))
    router_targets = set(callers["callers"]["router"]["allowed_targets"])

    for target in set(config.candidates) - {"general"}:
        assert target in router_targets, target
        assert "router" in profiles[target]["allowed_initiators"], target


def test_confident_single_target_is_selected() -> None:
    jev = _FakeJev({"calendar": 0.91, "mail": 0.05, "general": 0.04})

    decision = decide("明日の予定を教えて", client=jev, config=_config())

    assert isinstance(decision, RoutingDecision)
    assert decision.target == "calendar"
    assert decision.probability == pytest.approx(0.91)
    assert decision.fallback is False
    assert decision.reason == "confident"
    assert jev.calls[0]["candidates"] == _config().candidates


def test_probability_below_threshold_falls_back_to_general() -> None:
    jev = _FakeJev({"calendar": 0.46, "mail": 0.41, "general": 0.13})

    decision = decide("来週の空きを調べて候補日をメールで下書きして", client=jev, config=_config())

    assert decision.target == "general"
    assert decision.fallback is True
    assert decision.reason == "below_threshold"
    assert decision.probabilities["calendar"] == pytest.approx(0.46)


def test_threshold_boundary_is_inclusive() -> None:
    jev = _FakeJev({"mail": 0.8, "general": 0.2})

    decision = decide("受信メールを確認して", client=jev, config=_config())

    assert decision.target == "mail"
    assert decision.fallback is False


def test_general_choice_is_not_a_fallback() -> None:
    jev = _FakeJev({"general": 0.8, "calendar": 0.2})

    decision = decide("こんにちは", client=jev, config=_config())

    assert decision.target == "general"
    assert decision.fallback is False
    assert decision.reason == "general_selected"


def test_classifier_error_falls_back_to_general() -> None:
    decision = decide("明日の予定", client=_FakeJev(error=RuntimeError("boom")), config=_config())

    assert decision.target == "general"
    assert decision.fallback is True
    assert decision.reason == "classifier_error"


def test_slow_classifier_times_out_to_general() -> None:
    started = time.monotonic()
    decision = decide(
        "明日の予定",
        client=_FakeJev({"calendar": 0.99}, delay=1.0),
        config=_config(timeout_seconds=0.05),
    )

    assert time.monotonic() - started < 0.8
    assert decision.target == "general"
    assert decision.fallback is True
    assert decision.reason == "timeout"


def test_unknown_labels_are_ignored_and_empty_result_falls_back() -> None:
    decision = decide("x", client=_FakeJev({"shell": 0.99}), config=_config())

    assert decision.target == "general"
    assert decision.fallback is True
    assert decision.reason == "invalid_response"


def test_conversation_context_is_included_in_classifier_state() -> None:
    jev = _FakeJev({"calendar": 0.9, "general": 0.1})
    context = "USER:\n会議を登録して\nASSISTANT via calendar:\n登録しました"

    decide("それを明日にずらして", client=jev, config=_config(), conversation_context=context)

    state = jev.calls[0]["state"]
    assert state == (
        "Recent conversation:\n"
        f"{context}\n"
        "Current user request:\n"
        "それを明日にずらして"
    )


def test_typesafe_client_sends_choice_question_and_reads_probabilities() -> None:
    """Contract: https://docs.typesafe.ai/api — POST /v1/systemone with a choice question."""

    class _Sdk:
        def __init__(self) -> None:
            self.kwargs: dict = {}

        def system_one(self, **kwargs):
            self.kwargs = kwargs
            return {
                "model": "jev-1.13.0",
                "answers": {
                    "route": {
                        "choice": "calendar",
                        "probabilities": {"calendar": 0.7, "general": 0.3},
                        "confidence": 0.7,
                    }
                },
            }

    sdk = _Sdk()
    client = TypeSafeJevClient(model="jev-latest", sdk_client=sdk)

    result = client.classify(
        state="明日の予定",
        candidates={"calendar": "予定", "general": "不明"},
        instructions="担当を選ぶ",
    )

    assert result == {"calendar": 0.7, "general": 0.3}
    assert sdk.kwargs["model"] == "jev-latest"
    assert sdk.kwargs["state"] == "明日の予定"
    question = sdk.kwargs["questions"]["route"]
    assert question["type"] == "choice"
    assert question["instructions"] == "担当を選ぶ"
    assert question["criteria"] == {"calendar": "予定", "general": "不明"}


def test_typesafe_client_requires_api_key_from_environment(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    path = tmp_path / "router.yml"
    path.write_text("provider: typesafe\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="TYPESAFE_API_KEY"):
        TypeSafeJevClient.from_environment(load_router_config(path))
