"""Review follow-ups: production wiring, failure paths, and fact preservation."""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import sys
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

DESIGN_ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(DESIGN_ROOT))

from router_layer import RouterConfig, RoutingDecision, decide, load_router_config  # noqa: E402
from runtime import persona as persona_runtime  # noqa: E402
from runtime.persona import PersonaRenderer, facts_preserved  # noqa: E402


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


class _AuthorizedGateway:
    def _is_user_authorized_for_source(self, source) -> bool:
        return True


GATEWAY = _AuthorizedGateway()


class _Context:
    def __init__(self) -> None:
        self.tools: dict[str, dict] = {}
        self.hooks: dict[str, list] = {}

    def register_tool(self, **kwargs) -> None:
        self.tools[kwargs["name"]] = kwargs

    def register_hook(self, hook_name, callback) -> None:
        self.hooks.setdefault(hook_name, []).append(callback)


def _event(text: str, *, chat_id: str = "general-1", thread_id: str | None = "thread-9"):
    source = SimpleNamespace(platform="discord", chat_id=chat_id, thread_id=thread_id, profile="general")
    return SimpleNamespace(text=text, source=source)


def _distribution(target: str, probability: float) -> dict[str, float]:
    """One Jev choice distribution: the rest of the mass goes to the other side."""
    other = "calendar" if target == "general" else "general"
    return {target: probability, other: round(1 - probability, 6)}


def _decision(target: str, probability: float = 0.9) -> RoutingDecision:
    return RoutingDecision(
        target=target,
        probability=probability,
        probabilities=_distribution(target, probability),
        fallback=False,
        reason="confident",
    )


def _config(**overrides) -> RouterConfig:
    base = load_router_config()
    return RouterConfig(**{**base.__dict__, **overrides})


def _wait_for(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


# --- Router: production wiring -------------------------------------------------


def test_registered_router_dispatches_without_test_injection() -> None:
    """Break caught: no dispatcher is wired in production, so routing never happens."""
    plugin = _load_plugin("secretary_router")
    ran: list = []
    plugin.configure(
        decider=lambda message, conversation_context=None, current_target=None: _decision("calendar"),
        job_runner=ran.append,
    )
    context = _Context()
    plugin.register(context)
    [hook] = context.hooks["pre_gateway_dispatch"]

    assert hook(event=_event("明日の予定"), gateway=GATEWAY, session_store=None) == {"action": "skip"}
    assert _wait_for(lambda: len(ran) == 1)
    assert ran[0].target == "calendar"


def test_bounded_dispatcher_rejects_when_full_so_general_keeps_the_message() -> None:
    plugin = _load_plugin("secretary_router")
    release = threading.Event()
    dispatcher = plugin.BoundedDispatcher(runner=lambda job: release.wait(2), max_pending=1)
    try:
        dispatcher("job-1")
        with pytest.raises(RuntimeError):
            dispatcher("job-2")
    finally:
        release.set()


def test_policy_denied_target_is_not_skipped() -> None:
    """Break caught: a target that rejects the router's classification swallows the message."""
    plugin = _load_plugin("secretary_router")
    jobs: list = []
    plugin.configure(decider=lambda message, conversation_context=None, current_target=None: _decision("pi"), dispatcher=jobs.append)
    context = _Context()
    plugin.register(context)
    [hook] = context.hooks["pre_gateway_dispatch"]

    assert hook(event=_event("リポジトリを直して"), gateway=GATEWAY, session_store=None) is None
    assert jobs == []


def test_router_candidates_accept_confidential_messages() -> None:
    """Every routable target must accept the router's CONFIDENTIAL default."""
    policy = yaml.safe_load((DESIGN_ROOT / "policy" / "profiles.yml").read_text(encoding="utf-8"))
    profiles = policy["profiles"]
    for target in set(load_router_config().candidates) - {"general"}:
        assert profiles[target]["classification_ceiling"] in {"CONFIDENTIAL", "RESTRICTED"}, target


def test_recent_thread_messages_are_passed_as_conversation_context() -> None:
    plugin = _load_plugin("secretary_router")
    seen: list = []

    def decider(message, conversation_context=None, current_target=None):
        seen.append((message, conversation_context))
        return _decision("general", 0.3)

    plugin.configure(decider=decider, dispatcher=lambda job: None)
    context = _Context()
    plugin.register(context)
    [hook] = context.hooks["pre_gateway_dispatch"]

    hook(event=_event("会議を登録して"), gateway=GATEWAY, session_store=None)
    hook(event=_event("それを明日にずらして"), gateway=GATEWAY, session_store=None)
    hook(event=_event("別スレッド", thread_id="other"), gateway=GATEWAY, session_store=None)

    assert seen[0] == ("会議を登録して", None)
    assert seen[1] == ("それを明日にずらして", "USER:\n会議を登録して")
    assert seen[2] == ("別スレッド", None)


# --- Router: failure after skip ---------------------------------------------------


class _Poster:
    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.posts: list[str] = []

    def post(self, *, platform, chat_id, thread_id, text) -> None:
        if self.failures:
            self.failures -= 1
            raise RuntimeError("send failed")
        self.posts.append(text)


class _Renderer:
    def render(self, text: str) -> str:
        return text


def _job(plugin, target: str = "calendar"):
    return plugin.RouteJob(
        target=target,
        message="明日の予定",
        platform="discord",
        chat_id="general-1",
        thread_id="thread-9",
        decision=_decision(target),
    )


def test_run_job_reports_messenger_exception_to_the_user() -> None:
    plugin = _load_plugin("secretary_router")

    class _Broken:
        def send(self, **kwargs):
            raise RuntimeError("cli missing")

    poster = _Poster()
    plugin.run_job(_job(plugin), messenger=_Broken(), renderer=_Renderer(), poster=poster)

    [text] = poster.posts
    assert "calendar" in text


def test_run_job_retries_a_failed_post_once() -> None:
    plugin = _load_plugin("secretary_router")
    messenger = SimpleNamespace(
        send=lambda **kwargs: {"success": True, "status": "completed", "output": "10:00 会議", "error": None}
    )
    poster = _Poster(failures=1)

    plugin.run_job(_job(plugin), messenger=messenger, renderer=_Renderer(), poster=poster)

    assert poster.posts == ["10:00 会議"]


def test_run_job_logs_reason_codes_without_message_bodies(caplog) -> None:
    plugin = _load_plugin("secretary_router")
    messenger = SimpleNamespace(
        send=lambda **kwargs: {"success": False, "status": "timed_out", "output": "", "error": {"code": "TIMEOUT"}}
    )
    caplog.set_level(logging.INFO)

    plugin.run_job(_job(plugin), messenger=messenger, renderer=_Renderer(), poster=_Poster(failures=5))

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "timed_out" in logged
    assert "明日の予定" not in logged


# --- Router: hermes send ----------------------------------------------------------


def test_hermes_send_separates_options_checks_exit_and_splits_long_text() -> None:
    plugin = _load_plugin("secretary_router")
    calls: list = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    poster = plugin.HermesSendPoster(hermes_bin="hermes", runner=runner)
    poster.post(platform="discord", chat_id="c", thread_id=None, text="-x は引数ではない")
    assert calls[0][4] == "--"
    assert calls[0][5] == "-x は引数ではない"

    calls.clear()
    long_text = "\n".join("行" * 90 for _ in range(50))
    poster.post(platform="discord", chat_id="c", thread_id=None, text=long_text)
    assert len(calls) >= 3
    assert all(len(argv[-1]) <= 2000 for argv in calls)
    assert "".join(argv[-1] for argv in calls).replace("\n", "") == long_text.replace("\n", "")

    failing = plugin.HermesSendPoster(
        hermes_bin="hermes", runner=lambda argv, **kwargs: SimpleNamespace(returncode=2, stdout="", stderr="bad")
    )
    with pytest.raises(RuntimeError):
        failing.post(platform="discord", chat_id="c", thread_id=None, text="x")


# --- Router layer: bounded classifier and invalid values ----------------------------


class _SlowJev:
    def classify(self, *, state, candidates, instructions):
        time.sleep(0.5)
        return {"calendar": 0.99}


def test_hung_classifier_does_not_grow_threads_without_bound() -> None:
    before = threading.active_count()
    reasons = [
        decide("x", client=_SlowJev(), config=_config(timeout_seconds=0.02)).reason for _ in range(8)
    ]

    assert set(reasons) <= {"timeout", "busy"}
    assert threading.active_count() - before <= 2
    time.sleep(0.6)


@pytest.mark.parametrize(
    "raw",
    [
        {"calendar": None},
        {"calendar": "high"},
        {"calendar": float("nan")},
        {"calendar": float("inf")},
        {"calendar": 1.5},
        {"calendar": -0.1},
    ],
)
def test_invalid_probabilities_fall_back_without_raising(raw) -> None:
    client = SimpleNamespace(classify=lambda **kwargs: raw)

    decision = decide("x", client=client, config=_config())

    assert decision.target == "general"
    assert decision.fallback is True
    assert decision.reason == "invalid_response"


def test_without_conversation_context_the_state_is_the_message_only() -> None:
    seen: list = []

    def classify(*, state, candidates, instructions):
        seen.append(state)
        return {"calendar": 0.9, "general": 0.1}

    for context in (None, "", "   "):
        decide("今日", client=SimpleNamespace(classify=classify), config=_config(), conversation_context=context)

    assert seen == ["今日", "今日", "今日"]


def test_classifier_failures_are_logged_without_bodies(caplog) -> None:
    caplog.set_level(logging.INFO)

    def classify(**kwargs):
        raise RuntimeError("TYPESAFE_API_KEY=secret-value leaked in error")

    decide("社外秘の本文", client=SimpleNamespace(classify=classify), config=_config())

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "classifier_error" in logged
    assert "社外秘の本文" not in logged
    assert "secret-value" not in logged


def test_deploy_requirements_include_typesafe_sdk() -> None:
    requirements = (DESIGN_ROOT / "runtime" / "requirements.txt").read_text(encoding="utf-8")

    assert "typesafe-sdk" in requirements


# --- Persona: fact preservation -----------------------------------------------------


@pytest.mark.parametrize(
    ("original", "rewritten"),
    [
        ("承認していません。残高 500 円、10:00", "承認済みです。残高 5000 円、10:00"),
        ("送信は失敗しました。", "送信しました。"),
        ("会議は 9月26日 9:30 からです。", "会議は 9月27日 9:30 からです。"),
        ("下書きは送信されていません。", "下書きは送信されています。"),
        ("エラーが発生しました（CLI_FAILED）。", "無事に完了しました。"),
    ],
)
def test_facts_preserved_rejects_changed_numbers_and_polarity(original, rewritten) -> None:
    assert facts_preserved(original, rewritten) is False


@pytest.mark.parametrize(
    ("original", "rewritten"),
    [
        ("10:00 から定例会議です。", "わたしからお知らせしますね。10:00 から定例会議があります。"),
        ("下書きは送信されていません。", "お伝えします。下書きはまだ送信されていません。"),
        ("会議は 9月26日 9:30 からです。", "9月26日 9:30 から会議がありますよ。"),
    ],
)
def test_facts_preserved_accepts_voice_only_rewrites(original, rewritten) -> None:
    assert facts_preserved(original, rewritten) is True


def test_renderer_rejects_polarity_change_and_logs_reason(caplog) -> None:
    caplog.set_level(logging.INFO)
    renderer = PersonaRenderer(lambda system, user: "承認済みです。", soul="s", skill="k")

    assert renderer.render("承認していません。") == "承認していません。"
    assert any("facts_changed" in record.getMessage() for record in caplog.records)


def test_restricted_text_is_never_sent_to_the_persona_model() -> None:
    calls: list = []
    renderer = PersonaRenderer(lambda system, user: calls.append(user) or "x", soul="s", skill="k")

    text = "[RESTRICTED] 取引先の口座情報"
    assert renderer.render(text) == text
    assert calls == []


# --- Persona: OpenCodex transport and plugin failure paths --------------------------


def test_persona_uses_opencodex_responses_api(monkeypatch) -> None:
    captured: dict = {}

    class _Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data.decode("utf-8"))
        payload = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "おはようございます"}]}]}
        return _Response(json.dumps(payload).encode("utf-8"))

    monkeypatch.setenv("HERMES_OPENCODEX_KEY", "local-placeholder")
    monkeypatch.setattr(persona_runtime.urllib.request, "urlopen", fake_urlopen)

    renderer = PersonaRenderer.from_environment()

    assert renderer.render("おはよう") == "おはようございます"
    assert captured["url"].endswith("/responses")
    assert captured["body"]["model"] == "gemini-3.8-flash"
    assert captured["body"]["input"] == "おはよう"
    assert "instructions" in captured["body"]


def test_persona_render_tool_returns_original_when_renderer_cannot_start(monkeypatch) -> None:
    _install_registry_helpers(monkeypatch)
    plugin = _load_plugin("secretary_persona")
    plugin.set_renderer(None)

    def broken():
        raise RuntimeError("config missing")

    monkeypatch.setattr(persona_runtime.PersonaRenderer, "from_environment", classmethod(lambda cls: broken()))
    context = _Context()
    plugin.register(context)

    result = json.loads(context.tools["persona_render"]["handler"]({"text": "原文"}))
    assert result["text"] == "原文"
    [transform] = context.hooks["transform_llm_output"]
    assert transform(response_text="原文", session_id="", model="m", platform="gateway") is None
    plugin.set_renderer(None)
