from __future__ import annotations

import types
import json
from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest

from _support import REPO_ROOT, prepend_path
from _support import load_plugin as _load_plugin

prepend_path(REPO_ROOT)

from router_layer import RoutingDecision  # noqa: E402
from runtime.router import SpecialistMessenger  # noqa: E402
from runtime import escalation as escalation_runtime  # noqa: E402



class _Context:
    def __init__(self) -> None:
        self.hooks: dict[str, list] = {}

    def register_tool(self, **kwargs) -> None:  # pragma: no cover - router registers no tools
        raise AssertionError("router plugin must not register tools")

    def register_hook(self, hook_name, callback, **options) -> None:
        self.hooks.setdefault(hook_name, []).append(callback)


def _event(text: str, *, profile: str = "general", thread_id: str | None = "thread-9"):
    """The kwargs Hermes 1.0.0 passes to ``post_gateway_admission`` (gateway/run_inbound_consumer.py)."""
    source = {"platform": "discord", "chat_id": "general-1", "chat_type": "thread", "profile": profile}
    if thread_id:
        source["thread_id"] = thread_id
    return {
        "session_key": f"agent:main:discord:thread:general-1:{thread_id}",
        "platform": "discord",
        "source": source,
        "message_id": "m-1",
        "text": text,
    }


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

    def decider(message, conversation_context=None, current_target=None, image_paths=()):
        decided.append(message)
        if error is not None:
            raise error
        return decision

    plugin.configure(decider=decider, dispatcher=jobs.append)
    context = _Context()
    plugin.register(context)
    [hook] = context.hooks["post_gateway_admission"]
    return hook, jobs, decided


def test_confident_decision_skips_general_and_dispatches_job() -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, _ = _hook(plugin, decision=_decision("calendar"))

    result = hook(**_event("明日の予定を教えて"))

    assert result == {"action": "handled"}
    [job] = jobs
    assert job.target == "calendar"
    assert job.message == "明日の予定を教えて"
    assert (job.platform, job.chat_id, job.thread_id) == ("discord", "general-1", "thread-9")


def test_general_decision_lets_general_handle_the_message() -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, _ = _hook(plugin, decision=_decision("general", 0.3, fallback=True))

    assert hook(**_event("来週の空きとメール下書き")) is None
    assert jobs == []


def test_other_profiles_and_blank_messages_are_not_routed() -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, decided = _hook(plugin, decision=_decision("calendar"))

    assert hook(**_event("予定", profile="calendar")) is None
    assert hook(**_event("   ")) is None
    assert decided == []
    assert jobs == []


def test_router_failure_is_fail_open_to_general() -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, _ = _hook(plugin, error=RuntimeError("jev down"))

    assert hook(**_event("明日の予定")) is None
    assert jobs == []


def test_dispatcher_failure_is_fail_open_to_general() -> None:
    plugin = _load_plugin("secretary_router")

    def broken_dispatch(job) -> None:
        raise RuntimeError("queue full")

    plugin.configure(decider=lambda message, conversation_context=None, current_target=None: _decision("mail"), dispatcher=broken_dispatch)
    context = _Context()
    plugin.register(context)
    [hook] = context.hooks["post_gateway_admission"]

    assert hook(**_event("メール確認")) is None


class _Messenger:
    def __init__(self, result: dict) -> None:
        self.result = result
        self.calls: list[dict] = []

    def send(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


def test_admitted_image_only_post_reaches_specialist_without_paths_in_classifier(tmp_path) -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, decided = _hook(plugin, decision=_decision("calendar"))
    image = tmp_path / "calendar photo.png"
    image.touch()

    assert hook(
        **_event(""),
        image_paths=[image],
        media_paths=[str(tmp_path / "missing.png")],
        media_urls=[image.as_uri(), "https://example.invalid/photo.png"],
        attachments=[{"local_path": str(image)}],
    ) == {"action": "handled"}

    [job] = jobs
    assert decided == [plugin.IMAGE_ONLY_MESSAGE]
    messenger = _Messenger({"success": True, "output": "予定"})
    plugin.run_job(job, messenger=messenger)
    [call] = messenger.calls
    assert call["image_paths"] == (image.resolve(),)


def test_unsupported_image_only_posts_stay_with_general(tmp_path) -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, decided = _hook(plugin, decision=_decision("calendar"))
    image, other = tmp_path / "first.png", tmp_path / "second.png"
    image.touch()
    other.touch()

    assert hook(**_event(""), media_urls=["https://example.invalid/photo.png", "file://remote/photo.png"]) is None
    assert hook(**_event(""), media_paths=[image, other]) is None
    assert decided == []
    assert jobs == []


class _Poster:
    def __init__(self) -> None:
        self.posts: list[tuple] = []

    def post(self, *, platform, chat_id, thread_id, text) -> None:
        self.posts.append((platform, chat_id, thread_id, text))


def test_run_job_sends_as_router_and_posts_verbatim_to_origin_thread() -> None:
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

    plugin.run_job(job, messenger=messenger, poster=poster)

    [call] = messenger.calls
    assert call["target"] == "calendar"
    assert call["message"] == "明日の予定"
    assert poster.posts == [("discord", "general-1", "thread-9", "10:00 定例会議")]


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

    plugin.run_job(job, messenger=messenger, poster=poster)

    [(_, _, _, text)] = poster.posts
    assert "mail" in text
    assert "timed_out" in text


@pytest.mark.parametrize("dispatch_session", ["calendar", "calendar-after-compression"])
def test_specialist_escalation_continues_original_turn_in_general(tmp_path, monkeypatch, dispatch_session) -> None:
    monkeypatch.setattr(escalation_runtime, "_lease_directory", lambda home=None: tmp_path / "router-turns")
    profiles = {"calendar": "calendar", "general": "general"}
    monkeypatch.setattr(escalation_runtime, "resolve_caller_profile", lambda ids: profiles[ids["session_id"]])
    plugin = _load_plugin("secretary_router")
    hook, jobs, _ = _hook(plugin, decision=_decision("calendar"))
    original = "面接日程を調整して、その旨を会社にメールを送って"
    event = _event(original)
    event["source"]["user_id"] = "discord-requester"
    assert hook(**event) == {"action": "handled"}
    [job] = jobs
    escalation = _load_plugin("secretary_escalation")
    handlers = {}
    hooks = {}
    escalation.register(SimpleNamespace(
        register_tool=lambda **kwargs: handlers.update({kwargs["name"]: kwargs["handler"]}),
        register_hook=lambda name, handler: hooks.update({name: handler}),
        session_surface=lambda: "cli",
    ))
    handler = handlers["escalate_to_general"]
    sent = []

    def runner(argv, **options):
        payload = plugin.Path(argv[argv.index("--query-file") + 1]).read_text(encoding="utf-8")
        sent.append((argv, payload))
        if argv[2] == "calendar":
            hooks["pre_llm_call"](
                session_id="calendar", task_id="calendar-task", platform="cli",
                user_message=[{"type": "text", "text": payload}, {"type": "image_url"}],
            )
            response = CompletedProcess(argv, 0, "\n".join(map(json.dumps, (
                {"type": "tool_result", "name": "escalate_to_general", "output": handler({"reason": "Email needed", "context": "No changes made"}, session_id=dispatch_session, task_id="calendar-task")},
                {"type": "tool_result", "name": "escalate_to_general", "output": handler({"reason": "Duplicate"}, session_id=dispatch_session, task_id="calendar-task")},
                {"type": "result", "text": "Specialist stopping", "exit_code": 0},
            ))))
            hooks["post_llm_call"](session_id=dispatch_session, task_id="calendar-task")
            assert "error" in json.loads(handler({"reason": "Already finished"}, task_id="calendar-task"))
            return response
        plugin._pre_llm_call(session_id="general", task_id="general-task", user_message=payload, platform="cli")
        assert escalation_runtime.active_routed_turn("general-task") == {
            "target": "general", "user_id": "discord-requester",
        }
        plugin._post_llm_call(session_id="general", task_id="general-task", platform="cli")
        return CompletedProcess(argv, 0, json.dumps({
            "type": "result", "text": "General response", "session_id": "general", "exit_code": 0,
        }))

    poster = _Poster()
    messenger = SpecialistMessenger(caller_profile_id="router", runner=runner)
    plugin.run_job(job, messenger=messenger, poster=poster)

    assert [argv[2] for argv, _ in sent] == ["calendar", "general"]
    assert "--format" in sent[0][0]
    assert "-c" not in sent[1][0]
    assert all(s in sent[1][1] for s in (original, "Email needed", "No changes made"))
    assert "Duplicate" not in sent[1][1]
    assert plugin._THREADS[job.lane_key].current_target == "general"
    assert job.reply_slot.profile == "general"
    assert job.caller_session_id == "general"
    assert poster.posts == [("discord", "general-1", "thread-9", "General response")]
    assert plugin._continue_with_general(job, messenger, plugin.Escalation("Again", "")) is None
    assert len(sent) == 2

    plugin.configure(decider=lambda *args, **kwargs: _decision("general"), reset_state=False)
    assert hook(**_event("はい、送ってください")) is None
    injected = plugin._pre_llm_call(user_message="はい、送ってください")
    assert original in injected["context"]
    assert "ASSISTANT via general:\nGeneral response" in injected["context"]
    assert hook(**_event("ありがとう")) is None
    assert plugin._pre_llm_call(user_message="ありがとう") is None


def test_escalation_tool_rejects_empty_reason_and_non_cli_turn(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(escalation_runtime, "_lease_directory", lambda home=None: tmp_path / "router-turns")
    monkeypatch.setattr(escalation_runtime, "resolve_caller_profile", lambda _: "calendar")
    plugin = _load_plugin("secretary_escalation")
    surface = "cli"
    handlers = {}
    plugin.register(SimpleNamespace(
        register_tool=lambda **kwargs: handlers.update({kwargs["name"]: kwargs["handler"]}),
        register_hook=lambda *args: None,
        session_surface=lambda: surface,
    ))
    handler = handlers["escalate_to_general"]
    reason = {"reason": "Needs another specialist"}
    assert "error" in json.loads(handler(reason, session_id="calendar", task_id="calendar-task"))
    with escalation_runtime.routed_turn(target="calendar") as marker:
        escalation_runtime.bind_routed_turn(session_id="calendar", task_id="calendar-task", user_message=marker, platform="cli")
        escalation_runtime.bind_routed_turn(session_id="other", task_id="other-task", user_message=marker, platform="cli")
        assert "error" in json.loads(handler(reason, session_id="other", task_id="other-task"))
        assert "error" in json.loads(handler(reason, session_id="calendar"))
        assert "error" in json.loads(handler({"reason": ""}, session_id="calendar", task_id="calendar-task"))
        assert json.loads(handler(reason, session_id="calendar", task_id="calendar-task"))["context"] == ""
        surface = "discord"
        assert "error" in json.loads(handler(reason, session_id="calendar", task_id="calendar-task"))
    surface = "cli"
    assert "error" in json.loads(handler(reason, session_id="calendar", task_id="calendar-task"))
    escalation_runtime.clear_routed_turn(task_id="calendar-task")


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


def test_first_calendar_turn_posts_to_auto_thread_with_configured_hermes(monkeypatch, caplog) -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, _ = _hook(plugin, decision=_decision("calendar", 0.993))
    executable = "/opt/hermes/venv/bin/hermes"
    monkeypatch.setenv("HERMES_BIN", executable)
    calls = []

    def runner(argv, **kwargs):
        if argv[0] != executable:
            raise FileNotFoundError(argv[0])
        calls.append(argv)
        return CompletedProcess(argv, 0, '{"success":true,"message_id":"123"}', "")

    monkeypatch.setattr(plugin.subprocess, "run", runner)
    event = _event("明日の面接の時間は？", thread_id="456")
    event["source"].update(chat_id="456", parent_chat_id="789")
    event["message_id"] = "456"
    with caplog.at_level("INFO", logger="oci_hermes.router"):
        assert hook(**event) == {"action": "handled"}
        [job] = jobs
        plugin.run_job(
            job,
            messenger=SimpleNamespace(send=lambda **_: {"success": True, "output": "15:00〜17:00"}),
            poster=plugin.HermesSendPoster(),
        )

    assert calls == [[executable, "send", "--json", "--to", "discord:456:456", "--",
                      "15:00〜17:00\n-# generated by Calendar"]]
    assert 'message_id=456 current=None target=calendar reason=confident' in caplog.text
    assert 'probabilities={"calendar":0.993,"general":0.007}' in caplog.text
    assert event["text"] not in caplog.text
