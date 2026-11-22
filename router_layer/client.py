from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .config import RouterConfig


def _field(value: Any, name: str) -> Any:
    """Read ``name`` from a mapping or an SDK response model."""
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


@dataclass(frozen=True)
class ClassifierAnswer:
    """One System One request: the route choice distribution and an optional noul."""

    probabilities: Mapping[str, Any]
    domain_change: Any = None


class TypeSafeJevClient:
    """Thin adapter over TypeSafe System One choice (and noul) questions."""

    def __init__(
        self,
        *,
        model: str,
        sdk_client: Any,
        question_id: str = "route",
        domain_question_id: str = "domain_change",
    ) -> None:
        self.model = model
        self._sdk = sdk_client
        self.question_id = question_id
        self.domain_question_id = domain_question_id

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
        answer = self.classify_route(state=state, candidates=candidates, instructions=instructions)
        return dict(answer.probabilities)

    def classify_route(
        self,
        *,
        state: str,
        candidates: Mapping[str, str],
        instructions: str,
        domain_change_instructions: str | None = None,
    ) -> ClassifierAnswer:
        questions: dict[str, Any] = {
            self.question_id: {
                "type": "choice",
                "instructions": instructions,
                "criteria": dict(candidates),
            }
        }
        if domain_change_instructions:
            # Same request as the choice: no extra round trip for sticky routing.
            questions[self.domain_question_id] = {
                "type": "noul",
                "instructions": domain_change_instructions,
            }
        response = self._sdk.system_one(model=self.model, state=state, questions=questions)
        answers = _field(response, "answers")
        if not isinstance(answers, Mapping):
            answers = {}
        probabilities = _field(answers.get(self.question_id), "probabilities")
        domain_change = None
        if domain_change_instructions:
            domain_change = _field(answers.get(self.domain_question_id), "noul")
        return ClassifierAnswer(
            probabilities={str(key): value for key, value in probabilities.items()}
            if isinstance(probabilities, Mapping)
            else {},
            domain_change=domain_change,
        )
