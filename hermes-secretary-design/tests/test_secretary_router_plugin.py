from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

DESIGN_ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(DESIGN_ROOT))

from router_layer import RoutingDecision  # noqa: E402


def _load_plugin(name: str):
    plugin_dir = DESIGN_ROOT / "plugins" / name
    spec = importlib.util.spec_from_file_location(f"hermes_plugin_{name}", plugin_dir / "__init__.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _AuthorizedGateway:
    """Stands in for Hermes' own authorization check, which the hook must consult first."""

    def _is_user_authorized_for_source(self, source) -> bool:
        return True


GATEWAY = _AuthorizedGateway()


class _Context:
    def __init__(self) -> None:
        self.hooks: dict[str, list] = {}

    def register_tool(self, **kwargs) -> None:  # pragma: no cover - router registers no tools
        raise AssertionError("router plugin must not register tools")

    def register_hook(self, hook_name, callback) -> None:
        self.hooks.setdefault(hook_name, []).append(callback)


def _event(text: str, *, profile: str = "general", thread_id: str | None = "thread-9"):
    source = SimpleNamespace(platform="discord", chat_id="general-1", thread_id=thread_id, profile=profile)
    return SimpleNamespace(text=text, source=source)


def _distribution(target: str, probability: float) -> dict[str, float]:
    """One Jev choice distribution: the rest of the mass goes to the other side."""
    other = "calendar" if target == "general" else "general"
    return {target: probability, other: round(1 - probability, 6)}


def _decision(target: str, probability: float = 0.9, *, fallback: bool = False) -> RoutingDecision:
    return RoutingDecision(
        target=target,
        probability=probability,
        probabilities=_distribution(target, probability),
        fallback=fallback,
        reason="confident" if not fallback else "below_threshold",
    )


def _hook(plugin, *, decision=None, error: Exception | None = None):
    jobs: list = []
    decided: list[str] = []

    def decider(message, conversation_context=None, current_target=None):
        decided.append(message)
        if error is not None:
            raise error
        return decision

    plugin.configure(decider=decider, dispatcher=jobs.append)
    context = _Context()
    plugin.register(context)
    [hook] = context.hooks["pre_gateway_dispatch"]
    return hook, jobs, decided


def test_confident_decision_skips_general_and_dispatches_job() -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, _ = _hook(plugin, decision=_decision("calendar"))

    result = hook(event=_event("明日の予定を教えて"), gateway=GATEWAY, session_store=None)

    assert result == {"action": "skip"}
    [job] = jobs
    assert job.target == "calendar"
    assert job.message == "明日の予定を教えて"
    assert (job.platform, job.chat_id, job.thread_id) == ("discord", "general-1", "thread-9")


def test_general_decision_lets_general_handle_the_message() -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, _ = _hook(plugin, decision=_decision("general", 0.3, fallback=True))

    assert hook(event=_event("来週の空きとメール下書き"), gateway=GATEWAY, session_store=None) is None
    assert jobs == []


def test_other_profiles_and_commands_are_not_routed() -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, decided = _hook(plugin, decision=_decision("calendar"))

    assert hook(event=_event("予定", profile="calendar"), gateway=GATEWAY, session_store=None) is None
    assert hook(event=_event("/new"), gateway=GATEWAY, session_store=None) is None
    assert hook(event=_event("   "), gateway=GATEWAY, session_store=None) is None
    assert decided == []
    assert jobs == []


def test_router_failure_is_fail_open_to_general() -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, _ = _hook(plugin, error=RuntimeError("jev down"))

    assert hook(event=_event("明日の予定"), gateway=GATEWAY, session_store=None) is None
    assert jobs == []


def test_dispatcher_failure_is_fail_open_to_general() -> None:
    plugin = _load_plugin("secretary_router")

    def broken_dispatch(job) -> None:
        raise RuntimeError("queue full")

    plugin.configure(decider=lambda message, conversation_context=None, current_target=None: _decision("mail"), dispatcher=broken_dispatch)
    context = _Context()
    plugin.register(context)
    [hook] = context.hooks["pre_gateway_dispatch"]

    assert hook(event=_event("メール確認"), gateway=GATEWAY, session_store=None) is None


class _Messenger:
    def __init__(self, result: dict) -> None:
        self.result = result
        self.calls: list[dict] = []

    def send(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


class _Renderer:
    def render(self, text: str) -> str:
        return "［整形］" + text


class _Poster:
    def __init__(self) -> None:
        self.posts: list[tuple] = []

    def post(self, *, platform, chat_id, thread_id, text) -> None:
        self.posts.append((platform, chat_id, thread_id, text))


def test_run_job_sends_as_router_renders_and_posts_to_origin_thread() -> None:
    plugin = _load_plugin("secretary_router")
    messenger = _Messenger({"success": True, "status": "completed", "output": "10:00 定例会議", "error": None})
    poster = _Poster()
    job = plugin.RouteJob(
        target="calendar",
        message="明日の予定",
        platform="discord",
        chat_id="general-1",
        thread_id="thread-9",
        decision=_decision("calendar"),
    )

    plugin.run_job(job, messenger=messenger, renderer=_Renderer(), poster=poster)

    [call] = messenger.calls
    assert call["target"] == "calendar"
    assert call["message"] == "明日の予定"
    assert poster.posts == [("discord", "general-1", "thread-9", "［整形］10:00 定例会議")]


def test_run_job_reports_specialist_failure_factually() -> None:
    plugin = _load_plugin("secretary_router")
    messenger = _Messenger(
        {"success": False, "status": "timed_out", "output": "", "error": {"code": "TIMEOUT"}}
    )
    poster = _Poster()
    job = plugin.RouteJob(
        target="mail",
        message="メール確認",
        platform="discord",
        chat_id="general-1",
        thread_id=None,
        decision=_decision("mail"),
    )

    plugin.run_job(job, messenger=messenger, renderer=_Renderer(), poster=poster)

    [(_, _, _, text)] = poster.posts
    assert "mail" in text
    assert "timed_out" in text


def test_default_messenger_uses_router_caller_identity(monkeypatch) -> None:
    plugin = _load_plugin("secretary_router")

    messenger = plugin.default_messenger()

    assert messenger.caller_profile_id == "router"


def test_hermes_send_poster_targets_discord_thread() -> None:
    plugin = _load_plugin("secretary_router")
    calls: list = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    poster = plugin.HermesSendPoster(hermes_bin="hermes", runner=runner)
    poster.post(platform="discord", chat_id="general-1", thread_id="thread-9", text="こんにちは")
    poster.post(platform="discord", chat_id="general-1", thread_id=None, text="やあ")

    first_argv, first_kwargs = calls[0]
    assert first_argv[:4] == ["hermes", "send", "--to", "discord:general-1:thread-9"]
    assert "こんにちは" in first_argv or first_kwargs.get("input") == "こんにちは"
    assert calls[1][0][:4] == ["hermes", "send", "--to", "discord:general-1"]
