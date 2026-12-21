"""Router classifier contracts against the real SDK request and response models."""

from __future__ import annotations

import base64
import json
from dataclasses import replace
from threading import Event
from types import SimpleNamespace

import httpx2
import pytest
from _support import REPO_ROOT, prepend_path
from google import genai

prepend_path(REPO_ROOT)

from router_layer import (
    GeminiDecisionClient,
    TypeSafeJevClient,
    decide,
    load_router_config,
)
from router_layer.client import classifier_from_environment

response_types = pytest.importorskip("typesafe_sdk._core.response_types")


def test_adapter_reads_sdk_system_one_response_model() -> None:
    """Break caught: dict-only parsing turns every live Jev answer into classifier_error."""
    response = response_types.SystemOneResponse.model_validate(
        {
            "model": "jev-1.13.0",
            "usage": {"input_tokens": 1, "output_tokens": 0},
            "answers": {
                "route": {
                    "type": "choice",
                    "choice": "calendar",
                    "confidence": 0.7,
                    "probabilities": {"calendar": 0.7, "general": 0.3},
                }
            },
        }
    )

    class _Sdk:
        def system_one(self, **kwargs):
            return response

    client = TypeSafeJevClient(model="jev-latest", sdk_client=_Sdk())

    assert client.classify(state="x", candidates={"calendar": "a", "general": "b"}, instructions="i") == {
        "calendar": 0.7,
        "general": 0.3,
    }


def test_typesafe_is_selectable_and_receives_the_router_timeout(monkeypatch, tmp_path) -> None:
    captured: dict = {}

    class _FakeClient:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

    import typesafe_sdk

    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    monkeypatch.setattr(typesafe_sdk, "TypeSafeClient", _FakeClient)

    path = tmp_path / "router.yml"
    path.write_text("provider: typesafe\n", encoding="utf-8")
    config = load_router_config(path)
    assert (config.model, config.api_key_env) == ("jev-latest", "TYPESAFE_API_KEY")
    assert isinstance(classifier_from_environment(config), TypeSafeJevClient)

    assert captured["timeout"] == config.timeout_seconds


def test_existing_jev_config_stays_text_only(tmp_path) -> None:
    path = tmp_path / "router.yml"
    path.write_text("model: jev-latest\n", encoding="utf-8")
    assert load_router_config(path).provider == "typesafe"
    calls = []
    sdk = SimpleNamespace(system_one=lambda **kwargs: calls.append(kwargs) or {"answers": {}})
    result = TypeSafeJevClient(model="jev-latest", sdk_client=sdk).classify_route(
        state="text only", candidates={"calendar": "予定"}, instructions="route",
        image_paths=(tmp_path / "image.png",),
    )
    assert not result.probabilities
    assert set(calls[0]) == {"model", "state", "questions"}
    assert calls[0]["state"] == "text only"


@pytest.mark.parametrize("with_image", [False, True])
def test_gemini_decisions_uses_v1beta_sdk_wire_contract(tmp_path, with_image) -> None:
    payloads = []
    image = tmp_path / "calendar.png"
    image.write_bytes(b"test-image-payload")

    def respond(request):
        assert request.method == "POST"
        assert request.url.path == "/v1beta/decisions"
        payloads.append(json.loads(request.content))
        return httpx2.Response(200, json={"answers": {
            "route": {"type": "choice", "choice": "calendar", "confidence": 0.85,
                      "probabilities": {"calendar": 0.85, "general": 0.15}},
            "domain_change": {"type": "noul", "noul": 0.9, "confidence": 0.95},
        }})

    with (
        httpx2.Client(transport=httpx2.MockTransport(respond)) as http,
        genai.Client(api_key="test", http_options={"api_version": "v1beta", "httpx_client": http}) as sdk,
    ):
        client = GeminiDecisionClient(model="gemini-decision-2", sdk_client=sdk)
        answer = client.classify_route(
            state="予定は？", candidates={"calendar": "予定", "general": "その他"},
            instructions="担当を選ぶ", domain_change_instructions="担当の変更が必要か",
            image_paths=(tmp_path / "missing.png", image) if with_image else (),
        )
    assert answer.probabilities == {"calendar": 0.85, "general": 0.15}
    assert answer.domain_change == 0.9
    [request] = payloads
    assert request["model"] == "gemini-decision-2"
    assert request["questions"] == {
        "route": {"type": "choice", "instructions": "担当を選ぶ", "criteria": {"calendar": "予定", "general": "その他"}},
        "domain_change": {"type": "noul", "instructions": "担当の変更が必要か"},
    }
    if with_image:
        body = request["input"][1]
        assert request["input"][0] == {"type": "text", "text": "予定は？"}
        assert body["type"] == "image"
        assert body["mime_type"] == "image/png"
        assert body["resolution"] == "low"
        assert base64.b64decode(body["data"]) == image.read_bytes()
    else:
        assert request["input"] == "予定は？"


def test_gemini_credentials_prefer_gemini_key_and_fall_back_to_google_key(monkeypatch) -> None:
    captured = []
    monkeypatch.setattr(genai, "Client", lambda **kwargs: captured.append(kwargs))
    monkeypatch.setenv("GOOGLE_API_KEY", "google-test")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test")
    config = load_router_config()
    assert isinstance(classifier_from_environment(config), GeminiDecisionClient)
    monkeypatch.delenv("GEMINI_API_KEY")
    classifier_from_environment(config)
    assert [call["api_key"] for call in captured] == ["gemini-test", "google-test"]
    assert captured[0]["http_options"] == {
        "api_version": "v1beta", "timeout": 3000, "retry_options": {"attempts": 1},
    }
    monkeypatch.delenv("GOOGLE_API_KEY")
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY or GOOGLE_API_KEY"):
        classifier_from_environment(config)


@pytest.mark.parametrize("failure", ["classifier_error", "timeout", "invalid_response"])
def test_gemini_classification_failure_keeps_current_specialist(failure) -> None:
    release = Event()

    def create(**_kwargs):
        if failure == "timeout":
            release.wait(timeout=2)
        if failure == "classifier_error":
            raise RuntimeError("service unavailable")
        return {"answers": {}}

    client = GeminiDecisionClient(model="gemini-decision-2", sdk_client=SimpleNamespace(
        decisions=SimpleNamespace(create=create)
    ))
    config = replace(load_router_config(), timeout_seconds=0.05 if failure == "timeout" else 3.0)
    try:
        result = decide("予定", config=config, client=client, current_target="calendar")
    finally:
        release.set()
    assert (result.target, result.fallback, result.reason) == ("calendar", True, failure)
