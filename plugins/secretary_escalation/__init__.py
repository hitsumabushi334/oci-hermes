from __future__ import annotations

import json

from runtime.escalation import TOOL, TOOLSET, Escalation

_SCHEMA = {
    "name": TOOL,
    "description": (
        "Hand a router-delegated request back to General when it needs multiple specialists "
        "or cannot be completed with your tools. Call before making changes if possible. "
        "Report any actions already attempted or completed and what is still outstanding. "
        "After calling, stop and do not call other tools."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "maxLength": 500},
            "context": {"type": "string", "maxLength": 1500, "default": ""},
        },
        "required": ["reason"],
        "additionalProperties": False,
    },
}


def register(ctx) -> None:
    def escalate(args):
        if ctx.session_surface() != "cli":
            return json.dumps({"error": "Automatic handoff is available only for router-delegated turns. Ask the user to continue in General."})
        request = Escalation.parse(args)
        if request is None:
            return json.dumps({"error": "Provide a short reason and optional context without credentials."})
        return json.dumps({
            "status": "escalation_requested",
            "reason": request.reason,
            "context": request.context,
            "message": "Stop now. The router handles this request if it delegated the turn; do not claim that the handoff has completed.",
        }, ensure_ascii=False)

    ctx.register_tool(name=TOOL, toolset=TOOLSET, schema=_SCHEMA, handler=escalate, emoji="↗")
