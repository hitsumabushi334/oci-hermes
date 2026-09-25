from __future__ import annotations

"""Rewrite user-facing gateway replies with the Persona profile voice."""

from typing import Any

from tools.registry import tool_result

from runtime import persona as persona_runtime
from runtime.persona import PersonaRenderer

PERSONA_RENDER_SCHEMA = {
    "name": "persona_render",
    "description": (
        "Rewrite text in the Persona voice while preserving protected facts "
        "(dates, times, IDs, URLs, numbers, negation and fenced code). "
        "RESTRICTED text is returned unchanged."
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "required": ["text"],
        "properties": {
            "text": {"type": "string"},
            "classification": {
                "type": "string",
                "enum": ["PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"],
            },
        },
    },
}


def set_renderer(renderer: PersonaRenderer | None) -> None:
    """Test/runtime hook: inject or clear the Persona renderer."""
    persona_runtime.set_renderer(renderer)


def _transform_llm_output(
    *,
    response_text: str,
    session_id: str,
    model: str,
    platform: str,
) -> str | None:
    del session_id, model
    # Only user-facing gateway turns; Bot-to-Bot CLI, subagent and cron turns
    # must reach their caller unchanged.
    if platform != "gateway":
        return None
    rendered = persona_runtime.render_or_original(response_text)
    return rendered if rendered != response_text else None


def _handle_persona_render(args: dict[str, Any], **_kwargs: Any) -> str:
    text = args.get("text", "")
    if not isinstance(text, str):
        text = ""
    if args.get("classification") == "RESTRICTED":
        return tool_result({"text": text})
    return tool_result({"text": persona_runtime.render_or_original(text)})


def register(ctx) -> None:
    ctx.register_hook("transform_llm_output", _transform_llm_output)
    ctx.register_tool(
        name="persona_render",
        toolset="secretary_persona",
        schema=PERSONA_RENDER_SCHEMA,
        handler=_handle_persona_render,
        emoji="✍",
    )
