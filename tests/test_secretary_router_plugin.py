from __future__ import annotations

import types
import sys
from types import SimpleNamespace

from _support import REPO_ROOT, prepend_path
from _support import load_plugin as _load_plugin

prepend_path(REPO_ROOT)

from router_layer import RoutingDecision  # noqa: E402
from runtime.discord_stream import DiscordStream  # noqa: E402
from runtime.router import SpecialistMessenger  # noqa: E402



class _Context:
    def __init__(self) -> None:
        self.hooks: dict[str, list] = {}

    def register_tool(self, **kwargs) -> None:  # pragma: no cover - router registers no tools
        raise AssertionError("router plugin must not register tools")

    def register_hook(self, hook_name, callback) -> None:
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


def test_delegated_discord_stream_edits_progress_text_and_signed_reply(monkeypatch) -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, _ = _hook(plugin, decision=_decision("calendar"))
    hook(**_event("予定は？"))
    calls = []
    times = [0.0]

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs["json"]))
        return SimpleNamespace(status_code=200, json=lambda: {"id": "234"})

    monkeypatch.setattr("runtime.discord_stream.requests.request", request)
    stream = DiscordStream("123", "test-token", clock=lambda: times[0])

    def send(**kwargs):
        emit = kwargs["on_event"]
        emit({"type": "tool_use", "name": "tool_describe"})
        emit({"type": "tool_use", "name": "calendar_list_events", "input": {"private": "not relayed"}})
        emit({"type": "text", "text": "予定は"})
        times[0] = 1
        emit({"type": "text", "text": "2件"})
        emit({"type": "text", "text": "です"})
        return {"success": True, "output": "予定は2件です"}

    poster = _Poster()
    plugin.run_job(jobs[0], messenger=SimpleNamespace(send=send), poster=poster, stream=stream)
    assert [method for method, _, _ in calls] == ["POST", "PATCH", "PATCH"]
    assert calls[0][1].endswith("/123/messages")
    assert calls[1][1].endswith("/123/messages/234")
    assert [body["content"] for _, _, body in calls] == [
        "-# 📅 calendar_list_events… ▉",
        "-# 📅 calendar_list_events…\n\n予定は2件 ▉",
        "予定は2件です\n-# generated by Calendar",
    ]
    assert all(body["allowed_mentions"] == {"parse": []} for _, _, body in calls)
    assert not poster.posts


def test_delegated_discord_stream_failed_final_edit_cleans_up_and_falls_back(monkeypatch) -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, _ = _hook(plugin, decision=_decision("calendar"))
    hook(**_event("予定は？"))
    methods = []

    def request(method, url, **kwargs):
        methods.append(method)
        return SimpleNamespace(status_code=503 if method == "PATCH" else 200, json=lambda: {"id": "234"})

    monkeypatch.setattr("runtime.discord_stream.requests.request", request)

    def send(**kwargs):
        kwargs["on_event"]({"type": "text", "text": "予定"})
        return {"success": True, "output": "予定は2件です"}

    poster = _Poster()
    plugin.run_job(jobs[0], messenger=SimpleNamespace(send=send), poster=poster,
                   stream=DiscordStream("123", "test-token"))
    assert methods == ["POST", "PATCH", "DELETE"]
    assert poster.posts == [("discord", "general-1", "thread-9", "予定は2件です")]


def test_delegated_discord_stream_flushes_latest_progress_without_another_event(monkeypatch) -> None:
    calls = []
    timers = []
    now = [10.0]

    class Timer:
        def __init__(self, delay, callback, args):
            self.delay = delay
            self.fire = lambda: callback(*args)
            self.cancelled = False

        def start(self):
            timers.append(self)

        def cancel(self):
            self.cancelled = True

    def request(method, url, **kwargs):
        calls.append((method, (kwargs["json"] or {}).get("content")))
        return SimpleNamespace(status_code=200, json=lambda: {"id": "234"})

    monkeypatch.setattr("runtime.discord_stream.threading.Timer", Timer)
    monkeypatch.setattr("runtime.discord_stream.requests.request", request)
    stream = DiscordStream("123", "test-token", clock=lambda: now[0])

    stream.on_event({"type": "tool_use", "name": "calendar_list_events"})
    now[0] = 10.25
    stream.on_event({"type": "tool_use", "name": "secretary_current_datetime"})
    stream.on_event({"type": "text", "text": "今"})
    [timer] = timers
    assert timer.delay == 0.75
    assert [method for method, _ in calls] == ["POST"]

    now[0] = 11.0
    timer.fire()
    assert calls[-1] == ("PATCH", "-# 📅 calendar_list_events…\n-# 🕒 secretary_current_datetime…\n\n今 ▉")

    stream.on_event({"type": "text", "text": "日"})
    assert stream.finish("今日\n-# generated by Calendar")
    assert timers[-1].cancelled
    timers[-1].fire()
    assert [method for method, _ in calls] == ["POST", "PATCH", "PATCH"]
    assert calls[-1][1] == "今日\n-# generated by Calendar"

    stream = DiscordStream("123", "test-token", clock=lambda: now[0])
    stream.on_event({"type": "text", "text": "partial"})
    stream.on_event({"type": "text", "text": " reply"})
    stream.discard()
    assert timers[-1].cancelled
    timers[-1].fire()
    assert [method for method, _ in calls[-2:]] == ["POST", "DELETE"]


def test_stream_never_publishes_long_reasoning_or_split_opening_tag(monkeypatch) -> None:
    bodies = []

    def request(method, url, **kwargs):
        bodies.append(kwargs["json"]["content"])
        return SimpleNamespace(status_code=200, json=lambda: {"id": "234"})

    monkeypatch.setattr("runtime.discord_stream.requests.request", request)
    times = iter(range(20))
    stream = DiscordStream("123", "test-token", clock=lambda: next(times))
    stream.on_event({"type": "text", "text": "Visible<rea"})
    stream.on_event({"type": "text", "text": "soning>" + "internal " * 600})
    stream.on_event({"type": "text", "text": "private</reasoning>"})
    stream.on_event({"type": "tool_use", "name": "calendar_list_events"})
    stream.on_event({"type": "text", "text": "<think>" + "hidden " * 750})
    assert stream.finish("Final answer")
    assert bodies[0] == "Visible ▉"
    assert bodies[-1] == "Final answer"
    assert not any(any(word in body for word in ("<", "internal", "private", "hidden")) for body in bodies)


def test_stream_keeps_showing_text_after_split_thinking_tag(monkeypatch) -> None:
    bodies = []

    def request(method, url, **kwargs):
        bodies.append(kwargs["json"]["content"])
        return SimpleNamespace(status_code=200, json=lambda: {"id": "234"})

    monkeypatch.setattr("runtime.discord_stream.requests.request", request)
    times = iter(range(20))
    stream = DiscordStream("123", "test-token", clock=lambda: next(times))
    stream.on_event({"type": "text", "text": "Visible <think"})
    assert bodies == ["Visible ▉"]
    stream.on_event({"type": "text", "text": "ing>still visible</thinking>"})
    assert bodies[-1] == "Visible <thinking>still visible</thinking> ▉"
    stream.on_event({"type": "text", "text": '<think mode="private"'})
    assert len(bodies) == 2
    stream.on_event({"type": "text", "text": ">internal"})
    assert len(bodies) == 2


def test_default_runner_uses_regular_poster_without_discord_token_or_platform(monkeypatch) -> None:
    plugin = _load_plugin("secretary_router")
    hook, jobs, _ = _hook(plugin, decision=_decision("calendar"))
    hook(**_event("予定は？"))
    job = jobs[0]
    job.thread_id = "123"
    messenger = _Messenger({"success": True, "output": "予定"})
    poster = _Poster()
    monkeypatch.setattr(plugin, "default_messenger", lambda: messenger)
    monkeypatch.setattr(plugin, "HermesSendPoster", type("TestPoster", (_Poster,), {
        "__new__": staticmethod(lambda cls: poster),
    }))
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    plugin._default_job_runner(job)
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "test-token")
    job.platform = "telegram"
    plugin._default_job_runner(job)
    assert [post[0] for post in poster.posts] == ["discord", "telegram"]
    assert all("on_event" not in call for call in messenger.calls)


def test_specialist_stream_reads_jsonl_and_uses_only_terminal_result(tmp_path) -> None:
    messenger = SpecialistMessenger(hermes_home=str(tmp_path))
    events = []
    argv = [sys.executable, "-c", '''
import json, os
print("non-protocol diagnostic")
for event in [
    {"type": "tool_use", "name": "calendar_list_events"},
    {"type": "tool_result", "output": "not a preview"},
    {"type": "text", "text": "preview"},
    {"type": "result", "text": os.environ["HERMES_HOME"], "exit_code": 0},
]:
    print(json.dumps(event), flush=True)
''']
    result = messenger._run_streaming_cli(argv, 5, {}, events.append)
    assert result.returncode == 0
    assert result.stdout == str(tmp_path)
    assert [event["type"] for event in events] == ["tool_use", "text"]

    missing = messenger._run_streaming_cli([sys.executable, "-c", "pass"], 5, {}, events.append)
    assert missing.returncode == 1
    assert missing.stdout == ""


def test_specialist_stream_creates_a_visible_bot_chat(monkeypatch) -> None:
    messenger = SpecialistMessenger(caller_profile_id="router")
    argv_seen = []

    def run(argv, timeout, child_env, on_event):
        argv_seen.extend(argv)
        return {"success": True, "output": "予定"}

    monkeypatch.setattr(messenger, "_run_streaming_cli", run)
    assert messenger.send(target="calendar", message="予定は？", on_event=lambda event: None)["success"]
    assert argv_seen[argv_seen.index("-c") + 1] == "Bot Chat"
    assert argv_seen[argv_seen.index("--format") + 1] == "stream-json"
    assert argv_seen[argv_seen.index("--source") + 1] == "cli"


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
