from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

from runtime.redact import contains_secret_text

TOOL = "escalate_to_general"
TOOLSET = "secretary_escalation"


@dataclass(frozen=True)
class Escalation:
    reason: str
    context: str

    @classmethod
    def parse(cls, fields: Mapping) -> Escalation | None:
        reason, context = fields.get("reason"), fields.get("context", "")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            return None
        if not isinstance(context, str) or len(context) > 1500:
            return None
        if contains_secret_text(reason + "\n" + context):
            return None
        return cls(reason.strip(), context.strip())

    @classmethod
    def from_event(cls, event: Mapping) -> Escalation | None:
        if event.get("type") != "tool_result" or event.get("name") != TOOL or event.get("is_error"):
            return None
        output = event.get("output")
        if not isinstance(output, str):
            return None
        try:
            payload = json.loads(output)
        except ValueError:
            return None
        if not isinstance(payload, dict) or payload.get("status") != "escalation_requested":
            return None
        return cls.parse(payload)
