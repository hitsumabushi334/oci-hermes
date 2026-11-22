from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

DESIGN_ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(DESIGN_ROOT))

from runtime.persona import PersonaRenderer, protected_spans  # noqa: E402


def _load_plugin(name: str):
    plugin_dir = DESIGN_ROOT / "plugins" / name
    spec = importlib.util.spec_from_file_location(f"hermes_plugin_{name}", plugin_dir / "__init__.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _install_registry_helpers(monkeypatch) -> None:
    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **kwargs: json.dumps(
        data if data is not None else kwargs, ensure_ascii=False
    )
    registry.tool_error = lambda message, **extra: json.dumps(
        {"error": str(message), **extra}, ensure_ascii=False
    )
    tools_package = types.ModuleType("tools")
    tools_package.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools_package)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)


class _Context:
    def __init__(self) -> None:
        self.tools: dict[str, dict] = {}
        self.hooks: dict[str, list] = {}

    def register_tool(self, **kwargs) -> None:
        self.tools[kwargs["name"]] = kwargs

    def register_hook(self, hook_name, callback) -> None:
        self.hooks.setdefault(hook_name, []).append(callback)


class _Renderer:
    def __init__(self, prefix: str = "わたしがお伝えします。") -> None:
        self.prefix = prefix
        self.calls: list[str] = []

    def render(self, text: str) -> str:
        self.calls.append(text)
        return self.prefix + text


FACTS = "明日 2026-09-26 10:00 から会議です。下書きID `draft-42` は承認待ちです。"


def test_protected_spans_cover_dates_times_ids_urls_and_code_blocks() -> None:
    text = FACTS + "\n詳細: https://example.com/x\n```approval\nmail.send draft-42\n```"

    spans = protected_spans(text)

    assert "2026-09-26" in spans
    assert "10:00" in spans
    assert "`draft-42`" in spans
    assert "https://example.com/x" in spans
    assert "```approval\nmail.send draft-42\n```" in spans


def test_renderer_uses_soul_and_skill_as_system_prompt() -> None:
    seen: dict[str, str] = {}

    def complete(system: str, user: str) -> str:
        seen["system"] = system
        seen["user"] = user
        return "わたしから: " + user

    renderer = PersonaRenderer(complete, soul="SOUL-TEXT", skill="SKILL-TEXT")

    assert renderer.render(FACTS) == "わたしから: " + FACTS
    assert "SOUL-TEXT" in seen["system"]
    assert "SKILL-TEXT" in seen["system"]
    assert seen["user"] == FACTS


def test_renderer_keeps_original_when_a_fact_is_lost() -> None:
    renderer = PersonaRenderer(lambda system, user: "明日の午前に会議があります。", soul="s", skill="k")

    assert renderer.render(FACTS) == FACTS


def test_renderer_fails_open_on_model_error_and_blank_output() -> None:
    def boom(system: str, user: str) -> str:
        raise RuntimeError("upstream down")

    assert PersonaRenderer(boom, soul="s", skill="k").render(FACTS) == FACTS
    assert PersonaRenderer(lambda s, u: "  ", soul="s", skill="k").render(FACTS) == FACTS
    assert PersonaRenderer(boom, soul="s", skill="k").render("") == ""


def test_plugin_rewrites_only_user_facing_gateway_turns(monkeypatch) -> None:
    _install_registry_helpers(monkeypatch)
    plugin = _load_plugin("secretary_persona")
    renderer = _Renderer()
    plugin.set_renderer(renderer)
    context = _Context()
    plugin.register(context)

    [transform] = context.hooks["transform_llm_output"]

    assert transform(response_text=FACTS, session_id="s1", model="m", platform="gateway") == (
        "わたしがお伝えします。" + FACTS
    )
    for platform in ("cli", "subagent", "cron", "api_server", ""):
        assert transform(response_text=FACTS, session_id="s1", model="m", platform=platform) is None
    assert renderer.calls == [FACTS]


def test_plugin_transform_fails_open(monkeypatch) -> None:
    _install_registry_helpers(monkeypatch)
    plugin = _load_plugin("secretary_persona")

    class _Broken:
        def render(self, text: str) -> str:
            raise RuntimeError("boom")

    plugin.set_renderer(_Broken())
    context = _Context()
    plugin.register(context)
    [transform] = context.hooks["transform_llm_output"]

    assert transform(response_text=FACTS, session_id="", model="m", platform="gateway") is None


def test_plugin_exposes_persona_render_tool_for_scheduled_delivery(monkeypatch) -> None:
    _install_registry_helpers(monkeypatch)
    plugin = _load_plugin("secretary_persona")
    plugin.set_renderer(_Renderer("整形: "))
    context = _Context()
    plugin.register(context)

    entry = context.tools["persona_render"]
    assert entry["toolset"] == "secretary_persona"
    result = json.loads(entry["handler"]({"text": FACTS}))
    assert result["text"] == "整形: " + FACTS


def test_persona_service_bundles_japanese_tech_writing_skill() -> None:
    skill = DESIGN_ROOT / "services" / "persona" / "skills" / "japanese-tech-writing" / "SKILL.md"
    text = skill.read_text(encoding="utf-8")

    assert text.startswith("---\n")
    front = text.split("---\n")[1]
    assert "name: japanese-tech-writing" in front
    assert "license:" in front
    assert (DESIGN_ROOT / "services" / "persona" / "SOUL.md").is_file()
    assert (DESIGN_ROOT / "services" / "persona" / "system-prompt.md").is_file()
