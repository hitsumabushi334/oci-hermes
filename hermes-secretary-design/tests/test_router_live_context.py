"""Live Jev check: follow-ups that refer to an Assistant reply route on the transcript.

Run with TYPESAFE_API_KEY set:  uv run pytest -p no:cacheprovider -q -s -m live tests/test_router_live_context.py
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

DESIGN_ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(DESIGN_ROOT))

RESEARCH_REPLY = (
    "Qwen3.8 には 27B の dense 版と 35B-A3B の MoE 版があります。"
    "1. 27B は推論が安定し、2. 35B-A3B は少ない活性パラメータで高速です。"
)


def _load_plugin():
    spec = importlib.util.spec_from_file_location(
        "hermes_plugin_secretary_router_live", DESIGN_ROOT / "plugins" / "secretary_router" / "__init__.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Gateway:
    def _is_user_authorized_for_source(self, source) -> bool:
        return True


class _Allow:
    def check(self, target, **kwargs) -> None:
        return None


class _Live:
    def __init__(self, monkeypatch, thread_id: str) -> None:
        self.plugin = _load_plugin()
        monkeypatch.setattr(self.plugin, "default_messenger", lambda: _Allow())
        self.jobs: list = []
        self.trace: list[tuple[str, str, str, dict]] = []

        def decider(message, conversation_context=None, current_target=None):
            decision = self.plugin._default_decider(
                message, conversation_context=conversation_context, current_target=current_target
            )
            self.trace.append((message, decision.target, decision.reason, decision.probabilities))
            return decision

        self.plugin.configure(decider=decider, dispatcher=self.jobs.append)
        self.hooks: dict[str, list] = {}
        self.plugin.register(SimpleNamespace(register_hook=lambda name, cb: self.hooks.setdefault(name, []).append(cb)))
        self.thread_id = thread_id

    def say(self, text: str):
        source = SimpleNamespace(
            platform="discord", chat_id="general-1", thread_id=self.thread_id, profile="general", is_bot=False
        )
        return self.hooks["pre_gateway_dispatch"][0](
            event=SimpleNamespace(text=text, source=source), gateway=_Gateway(), session_store=None
        )

    def answer(self, text: str, reply: str, result) -> None:
        """Complete the turn as the routed specialist or General would."""
        if result == {"action": "skip"}:
            self.plugin._fill_reply(self.jobs[-1], reply)
        else:
            given = (result or {}).get("text") or text
            self.hooks["post_llm_call"][0](user_message=given, assistant_response=reply, platform="discord")


@pytest.fixture
def live(monkeypatch):
    if not os.getenv("TYPESAFE_API_KEY", "").strip():
        pytest.skip("TYPESAFE_API_KEY is unset")
    return lambda thread_id: _Live(monkeypatch, thread_id)


def _report(trace) -> None:
    for message, target, reason, probabilities in trace:
        top = sorted(probabilities.items(), key=lambda item: -item[1])[:3]
        print(f"{target:<10} {reason:<15} {top} <- {message}")


@pytest.mark.live
def test_live_follow_ups_stay_with_the_researcher(live) -> None:
    run = live("live-qwen")
    turns = [
        ("最新のQwenについて調べて", RESEARCH_REPLY),
        ("もう少し詳しく教えて", "27B は長文で、35B-A3B はコード生成で強みがあります。"),
        ("35B版とも比較して", "35B-A3B は 27B より約 2 倍速く、精度はほぼ同等です。"),
        ("その内容を表にして", "| モデル | 速度 | 精度 |\n| 27B | 1x | 高 |\n| 35B-A3B | 2x | 高 |"),
        ("明日の15時にカレンダーへ予定として登録して", "登録しました。"),
    ]
    for text, reply in turns:
        result = run.say(text)
        run.answer(text, reply, result)
    _report(run.trace)

    targets = [target for _, target, _, _ in run.trace]
    assert targets[0] == "researcher"
    assert targets[1] == "researcher", "an anaphoric follow-up left the researcher"
    assert targets[4] == "calendar"


@pytest.mark.live
@pytest.mark.parametrize("follow_up", ["その中の2番目をもっと詳しく", "それの出典は？", "さっきの結果をもう一度まとめて"])
def test_live_anaphora_to_the_assistant_reply_stays(live, follow_up) -> None:
    run = live(f"live-{follow_up}")
    result = run.say("最新のQwenについて調べて")
    run.answer("最新のQwenについて調べて", RESEARCH_REPLY, result)
    run.say(follow_up)
    _report(run.trace)

    assert [target for _, target, _, _ in run.trace] == ["researcher", "researcher"]


@pytest.mark.live
def test_live_event_anaphora_moves_to_calendar(live) -> None:
    run = live("live-event")
    result = run.say("今週末の東京のイベントを調べて")
    run.answer("今週末の東京のイベントを調べて", "イベントA（土曜 13時）とイベントB（日曜 15時）があります。", result)
    run.say("そのイベントBをカレンダーに登録して")
    _report(run.trace)

    assert [target for _, target, _, _ in run.trace] == ["researcher", "calendar"]
