"""The Jev adapter must read the real SDK response model, not only dicts."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

DESIGN_ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(DESIGN_ROOT))

from router_layer import TypeSafeJevClient, load_router_config  # noqa: E402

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


def test_sdk_client_receives_the_router_timeout(monkeypatch) -> None:
    captured: dict = {}

    class _FakeClient:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

    import typesafe_sdk

    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    monkeypatch.setattr(typesafe_sdk, "TypeSafeClient", _FakeClient)

    TypeSafeJevClient.from_environment(load_router_config())

    assert captured["timeout"] == load_router_config().timeout_seconds
