from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from .config import RouterConfig


def _field(value: Any, name: str) -> Any:
    """Read ``name`` from a mapping or an SDK response model."""
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


class TypeSafeJevClient:
    """Thin adapter over TypeSafe System One choice questions."""

    def __init__(self, *, model: str, sdk_client: Any, question_id: str = "route") -> None:
        self.model = model
        self._sdk = sdk_client
        self.question_id = question_id

    @classmethod
    def from_environment(cls, config: RouterConfig) -> TypeSafeJevClient:
        api_key = os.getenv(config.api_key_env, "").strip()
        if not api_key:
            raise RuntimeError(f"{config.api_key_env} is required")
        from typesafe_sdk import TypeSafeClient  # delayed import for tests without the SDK

        # The HTTP timeout bounds the abandoned worker too, not only the wait.
        sdk = TypeSafeClient(api_key=api_key, timeout=config.timeout_seconds)
        return cls(model=config.model, sdk_client=sdk)

    def classify(
        self,
        *,
        state: str,
        candidates: Mapping[str, str],
        instructions: str,
    ) -> dict[str, Any]:
        response = self._sdk.system_one(
            model=self.model,
            state=state,
            questions={
                self.question_id: {
                    "type": "choice",
                    "instructions": instructions,
                    "criteria": dict(candidates),
                }
            },
        )
        answers = _field(response, "answers")
        answer = answers.get(self.question_id) if isinstance(answers, Mapping) else None
        probabilities = _field(answer, "probabilities")
        if not isinstance(probabilities, Mapping):
            return {}
        return {str(key): value for key, value in probabilities.items()}
