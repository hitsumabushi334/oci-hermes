from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from threading import Event
from types import SimpleNamespace

import pytest
from _support import load_plugin
from jsonschema import Draft202012Validator

from router_layer import GeminiDecisionClient, RoutingDecision, dst, load_router_config
from router_layer import client as classifier
from router_layer import config as router_config
from router_layer.discord_output import sign_final_chunk, strip_own_bot_signature
from router_layer.research_boundary import allows_public_search
from runtime.calendar_events import EVENT_FILE, JOB_ID, read_events, write_event
from runtime.config import (
    RuntimeSettings,
    render_gateway_config,
    render_profile_configs,
    resolve_service_model_block,
)
from runtime.router import SpecialistMessenger

NOW = datetime(2026, 12, 22, 15, 5, tzinfo=UTC)
LANE = ("owner", "discord", "general-id", "thread-id")


def row(title: str, hour: int = 15) -> dict[str, str | None]:
    return {
        "event_id": f"id-{hour}", "reference_id": None, "title": title,
        "start_jst": f"2026-12-24T{hour:02}:00:00+09:00",
        "end_jst": f"2026-12-24T{hour:02}:30:00+09:00",
    }


def hook_event(text: str):
    return {
        "session_key": "thread", "platform": "discord", "text": text,
        "source": {"profile": "general", "chat_id": LANE[2], "thread_id": LANE[3], "user_id": LANE[0]},
    }


def decision(target: str) -> RoutingDecision:
    return RoutingDecision(target, 1.0, {target: 1.0}, False, "confident")


def test_dialog_state_jst_filters_candidates_in_either_completion_order():
    store = dst.Store()
    first, _ = store.begin(LANE, NOW, "明日の予定")
    assert store.apply_events(first, [row("株式会社午前テスト 面接", 10), row("合同会社午後テスト 面接")])
    assert store.apply_user(first, dst.extract_user_patch("明日の予定", NOW))
    assert store.snapshot(LANE).target_date_jst == "2026-12-24"
    assert len(store.snapshot(LANE).company_candidates) == 2
    second, before = store.begin(LANE, NOW, "午後だけ")
    assert dst.supplements(before, "午後だけ", "calendar") == "対象日 (JST): 2026-12-24"
    assert store.apply_user(second, dst.extract_user_patch("午後だけ", NOW))
    state = store.snapshot(LANE)
    assert [event.event_id for event in state.event_refs] == ["id-15"]
    assert dst.supplements(state, "その会社の製品は？", "researcher") == "公開社名: 合同会社午後テスト"
    assert state.company_candidates[0].source == "calendar_event_title"
    assert state.company_candidates[0].confidence == "inferred"


def test_dialog_state_masks_pending_corrections_and_rejects_stale_or_invalid_patches():
    store = dst.Store()
    first, _ = store.begin(LANE, NOW)
    assert store.apply_events(first, [row("株式会社旧名 面接")])
    correction = "株式会社旧名ではなく株式会社新名です"
    second, _ = store.begin(LANE, NOW, correction)
    assert not store.apply_events(first, [row("株式会社旧名 面接")])
    assert store.snapshot(LANE).company_candidates == ()
    assert not store.apply_events(second, [{"event_id": "missing fields"}])
    assert not store.apply_user(second, {"transcript": "not allowed"})
    assert not store.apply_user(second, {"target_date_jst": "a valid date?"})
    assert not store.apply_user(replace(second, base_version=999), {"time_filter": "午後"})
    assert store.apply_user(second, dst.extract_user_patch(correction, NOW))
    assert store.apply_events(second, [row("株式会社旧名 面接")])
    assert store.snapshot(LANE).company_candidates == (dst.Company("株式会社新名", "user", "confirmed"),)
    assert store.snapshot(("other", *LANE[1:])).company_candidates == ()
    assert store.snapshot((*LANE[:3], "other-thread")).company_candidates == ()


@pytest.mark.parametrize("scope", ["来週", "今週", "来月", "今月", "1月8日", "週末"])
def test_new_calendar_scope_clears_old_date_and_time_without_waiting(scope):
    store = dst.Store()
    first, _ = store.begin(LANE, NOW, "明日の午後の面接")
    assert store.apply_user(first, dst.extract_user_patch("明日の午後の面接", NOW))
    assert store.apply_events(first, [row("株式会社旧名 面接")])
    text = f"{scope}のその会社の面接"
    second, before = store.begin(LANE, NOW, text)
    for target in ("jev", "calendar", "researcher"):
        assert dst.supplements(before, text, target) is None
    pending = store.snapshot(LANE)
    assert pending.target_date_jst is None and pending.time_filter is None
    assert not pending.event_refs and not pending.company_candidates
    later = {key: value.replace("2026-12-24", "2027-01-08") if value else value
             for key, value in row("株式会社新名 面接", 10).items()}
    assert store.apply_events(second, [later])
    assert store.apply_user(second, dst.extract_user_patch(text, NOW))
    assert store.snapshot(LANE).company_candidates[0].name == "株式会社新名"


def test_new_calendar_scope_keeps_an_explicit_time_filter():
    assert dst.extract_user_patch("来週の午前", NOW) == {"target_date_jst": None, "time_filter": "午前"}


@pytest.mark.parametrize("calendar_first", [False, True])
def test_model_only_date_change_drops_company_from_previous_scope(calendar_first):
    store = dst.Store()
    first, _ = store.begin(LANE, NOW)
    assert store.apply_user(first, {
        "target_date_jst": "2026-12-24",
        "company_candidates": (dst.Company("株式会社旧名", "user", "confirmed"),),
    })
    assert store.apply_events(first, [row("株式会社旧名 面接")])
    message = "前回の予定の翌日にずらしてください"
    assert dst.extract_user_patch(message, NOW) == {}
    second, _ = store.begin(LANE, NOW, message)
    new_event = row("株式会社新名 面接")
    new_event["start_jst"] = "2026-12-25T15:00:00+09:00"
    new_event["end_jst"] = "2026-12-25T15:30:00+09:00"
    if calendar_first:
        assert store.apply_events(second, [new_event])
    patch = dst.parse_user_json_patch(
        '[{"op":"replace","path":"/target_date_jst","value":"2026-12-25"}]', message
    )
    assert store.apply_user(second, patch)
    followup = "その会社の製品は？"
    if not calendar_first:
        pending = store.snapshot(LANE)
        assert not pending.event_refs
        assert dst.supplements(pending, followup, "researcher") is None
        assert store.apply_events(second, [new_event])
    assert dst.supplements(store.snapshot(LANE), followup, "researcher") == "公開社名: 株式会社新名"


@pytest.mark.parametrize("text", [
    "明後日の午前の面接予定を検索して",
    "明後日の午前のその会社のスケジュールを調べて",
    "明後日の午前を検索して",
])
def test_calendar_search_uses_new_date_and_passes_new_company_to_researcher(text):
    store = dst.Store()
    original = "明日の午後の面接"
    first, _ = store.begin(LANE, NOW, original)
    assert store.apply_user(first, dst.extract_user_patch(original, NOW))
    assert store.apply_events(first, [row("株式会社旧名 面接")])

    second, before = store.begin(LANE, NOW, text)
    assert dst.supplements(before, text, "calendar") is None
    assert store.apply_user(second, dst.extract_user_patch(text, NOW))
    new_event = row("株式会社新名 面接", 10)
    new_event["start_jst"] = "2026-12-25T10:00:00+09:00"
    new_event["end_jst"] = "2026-12-25T10:30:00+09:00"
    assert store.apply_events(second, [new_event])
    state = store.snapshot(LANE)
    assert (state.target_date_jst, state.time_filter) == ("2026-12-25", "午前")
    assert dst.supplements(state, "その会社が先月発表した主力製品を検索して", "researcher") == (
        "公開社名: 株式会社新名"
    )


@pytest.mark.parametrize("reference", ["その会社", "同社", "さっきの会社"])
def test_research_period_does_not_change_calendar_or_lose_company(reference):
    store = dst.Store()
    first, _ = store.begin(LANE, NOW, "明日の午後の面接")
    assert store.apply_user(first, dst.extract_user_patch("明日の午後の面接", NOW))
    assert store.apply_events(first, [row("株式会社サンプル 面接")])
    text = f"{reference}が先月の午前に発表した主力製品を調べて"
    _, before = store.begin(LANE, NOW, text)
    assert dst.extract_user_patch(text, NOW) == {}
    assert store.snapshot(LANE) == replace(before, turn=before.turn + 1)
    assert dst.supplements(before, text, "researcher") == "公開社名: 株式会社サンプル"


def test_research_period_without_a_company_reference_is_not_a_calendar_scope():
    assert dst.extract_user_patch("来月発売の主力製品を調べて", NOW) == {}


@pytest.mark.parametrize(
    "suffix",
    ("", "について調べて", "の主力製品を調べて", "を調べて", "は有名ですか",
     "が対象です", "に関する情報", "で検索して", "と比較して", "を",
     "の正しい製品情報を教えて", "の最新の事業概要を知りたい"),
)
def test_research_request_extracts_company_without_the_clause(suffix):
    company = "株式会社アストロン"
    request = company + suffix
    assert dst.requested_companies(request) == (company,)
    assert dst.extract_user_patch(request, NOW)["company_candidates"] == (
        dst.Company(company, "user", "confirmed"),
    )
    assert allows_public_search("web_search", {"query": company + " 主力製品"}, company)


def test_company_extraction_preserves_internal_kana_and_multiple_names():
    assert dst.company_names("株式会社ほけんの窓口と合同会社とまとを調べて") == (
        "株式会社ほけんの窓口", "合同会社とまと",
    )
    assert allows_public_search("web_search", {"query": "合同会社とまと 公式"}, "合同会社とまと")
    assert dst.requested_companies("その会社について調べて") == ()


def test_jev_does_not_wait_for_pending_extraction(monkeypatch):
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    plugin = load_plugin("secretary_router")
    running, release, done = Event(), Event(), Event()

    def blocked_extraction(*args):
        running.set()
        try:
            assert release.wait(3)
            return {}
        finally:
            done.set()

    def decide(*args, **kwargs):
        assert running.wait(3)
        assert not done.is_set()
        assert "supplement" not in kwargs
        return decision("general")

    monkeypatch.setattr(dst, "extract_user_patch", blocked_extraction)
    plugin.configure(decider=decide)
    try:
        assert plugin._post_gateway_admission(**hook_event("明日の予定")) is None
    finally:
        release.set()
        assert done.wait(3)


def test_dst_service_resolves_opencode_go_hy4_flash():
    assert resolve_service_model_block("dst") == {
        "default": "hy4-flash",
        "provider": "opencode-go",
        "base_url": "https://opencode.ai/zen/go/v1",
        "api_mode": "chat_completions",
    }


def test_dst_never_sends_restricted_message_or_retained_state(monkeypatch):
    plugin = load_plugin("secretary_router")
    calls = []
    monkeypatch.setattr(plugin, "request_dst_patch", calls.append)
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        first_message = "RESTRICTED: 株式会社サンプルとの面接"
        ticket, previous = plugin._DST.begin(LANE, NOW, first_message)
        plugin._schedule_extraction(ticket, first_message, previous)
        worker.submit(lambda: None).result()
        followup = "午後だけ"
        ticket, previous = plugin._DST.begin(LANE, NOW, followup)
        assert previous.company_candidates == (dst.Company("株式会社サンプル", "user", "confirmed"),)
        plugin._schedule_extraction(ticket, followup, previous)
    assert calls == []
    assert plugin._DST.snapshot(LANE).time_filter == "午後"


def test_dst_resumes_after_nonrestricted_calendar_scope_replaces_old_state(monkeypatch):
    plugin = load_plugin("secretary_router")
    calls = []
    monkeypatch.setattr(plugin, "request_dst_patch", calls.append)
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        for message in ("RESTRICTED: 株式会社旧名との面接", "明日の午後の予定", "同じ日の予定は？"):
            ticket, previous = plugin._DST.begin(LANE, NOW, message)
            plugin._schedule_extraction(ticket, message, previous)
            worker.submit(lambda: None).result()
    [payload] = calls
    assert payload["message"] == "同じ日の予定は？"
    assert payload["state"] == {"target_date_jst": "2026-12-24", "time_filter": "午後", "company_candidates": []}


@pytest.mark.parametrize(
    ("messages", "chars", "expected"),
    [
        (2, 100, ({"role": "user", "text": "予定一覧を教えて"}, {"role": "assistant", "text": "1件目、2件目"})),
        (4, 10, ({"role": "user", "text": "予定一"}, {"role": "assistant", "text": "1件目、2件目"})),
    ],
)
def test_dst_admission_sends_only_bounded_prior_history(monkeypatch, messages, chars, expected):
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    plugin = load_plugin("secretary_router")
    plugin.configure(decider=lambda *_, **__: decision("general"))
    config = replace(load_router_config(), history_messages=messages, handoff_max_chars=chars)
    monkeypatch.setattr(plugin, "load_router_config", lambda: config)
    calls = []
    monkeypatch.setattr(plugin, "request_dst_patch", calls.append)
    event = hook_event("2件目の日の午後は？")
    key = plugin._history_key(event["platform"], event["source"]["chat_id"], event["session_key"])
    with plugin._STATE_LOCK:
        plugin._thread_state(key, config).transcript.extend((
            plugin.TurnEntry("assistant", "general", "RESTRICTED (outside the DST history)", max_chars=100),
            plugin.TurnEntry("user", None, "予定一覧を教えて", max_chars=100, recorded_at=NOW),
            plugin.TurnEntry("assistant", "calendar", "1件目、2件目", max_chars=100, recorded_at=NOW),
            plugin.TurnEntry("assistant", "general", None, max_chars=100),
        ))
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        plugin._post_gateway_admission(**event)
    [payload] = calls
    assert payload["message"] == event["text"]
    assert payload["history"] == tuple(
        dict(turn, timestamp_jst="2026-12-23T00:05:00+09:00") for turn in expected
    )


def test_dst_restricted_assistant_history_falls_back_even_if_marker_was_clipped(monkeypatch):
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    plugin = load_plugin("secretary_router")
    plugin.configure(decider=lambda *_, **__: decision("general"))
    calls = []
    monkeypatch.setattr(plugin, "request_dst_patch", calls.append)
    event = hook_event("午後だけ")
    key = plugin._history_key(event["platform"], event["source"]["chat_id"], event["session_key"])
    with plugin._STATE_LOCK:
        state = plugin._thread_state(key, load_router_config())
        state.transcript.append(plugin.TurnEntry("assistant", "calendar", "予定: RESTRICTED", max_chars=3))
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        plugin._post_gateway_admission(**event)
    assert calls == []
    assert plugin._DST.snapshot(LANE).time_filter == "午後"


@pytest.mark.parametrize("target", ["general", "calendar"])
def test_dst_blocks_unmarked_reply_to_restricted_input_until_it_leaves_history(monkeypatch, target):
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    plugin = load_plugin("secretary_router")
    jobs, calls = [], []
    plugin.configure(decider=lambda *_, **__: decision(target), dispatcher=jobs.append)
    config = replace(load_router_config(), history_messages=2)
    monkeypatch.setattr(plugin, "load_router_config", lambda: config)
    monkeypatch.setattr(plugin, "default_messenger", lambda: SimpleNamespace(check=lambda *a, **kw: None))
    monkeypatch.setattr(plugin, "request_dst_patch", calls.append)
    restricted = "RESTRICTED: 株式会社旧名との面接"
    reply = "株式会社旧名との面接ですね。"
    clean = "明日の予定"
    event = hook_event(restricted)
    key = plugin._history_key(event["platform"], event["source"]["chat_id"], event["session_key"])

    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        plugin._post_gateway_admission(**event)
        if target == "general":
            plugin._post_llm_call(user_message=restricted, assistant_response=reply)
        else:
            plugin._fill_reply(jobs[0], reply)
        worker.submit(lambda: None).result()
        plugin._post_gateway_admission(**hook_event(clean))
        worker.submit(lambda: None).result()
        assert not plugin._DST.snapshot(LANE).contains_restricted
        with plugin._STATE_LOCK:
            transcript = [entry for entry in plugin._thread_state(key, config).transcript if entry.text]
            assert [(entry.text, entry.restricted) for entry in transcript[-2:]] == [(reply, True), (clean, False)]
        plugin._post_gateway_admission(**hook_event("午後だけ"))
        worker.submit(lambda: None).result()
        assert calls == []
        plugin._post_gateway_admission(**hook_event("同じ日の予定は？"))
    [payload] = calls
    assert payload["message"] == "同じ日の予定は？"


@pytest.mark.parametrize("message", ["午後だけ", "明日の午後の予定"])
def test_dst_empty_model_patch_keeps_repeated_scope(monkeypatch, message):
    plugin = load_plugin("secretary_router")
    monkeypatch.setattr(plugin, "request_dst_patch", lambda _: "[]")
    ticket, _ = plugin._DST.begin(LANE, NOW)
    assert plugin._DST.apply_user(ticket, {"target_date_jst": "2026-12-24", "time_filter": "午後"})
    ticket, previous = plugin._DST.begin(LANE, NOW, message)
    assert plugin._DST.snapshot(LANE).time_filter is None
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        plugin._schedule_extraction(ticket, message, previous)
    state = plugin._DST.snapshot(LANE)
    assert (state.target_date_jst, state.time_filter) == ("2026-12-24", "午後")


@pytest.mark.parametrize(
    ("response", "date", "period", "has_company"),
    [
        ([
            {"op": "add", "path": "/target_date_jst", "value": "2026-12-27"},
            {"op": "remove", "path": "/time_filter"},
            {"op": "replace", "path": "/company_candidates", "value": ["株式会社サンプル"]},
        ], "2026-12-27", None, True),
        ([], "2026-12-25", None, False),
        ([
            {"op": "replace", "path": "/target_date_jst", "value": "2026-12-27"},
            {"op": "add", "path": "/event_refs", "value": []},
        ], "2026-12-25", "午後", True),
        ([{"op": "test", "path": "/time_filter", "value": "午後"}], "2026-12-25", "午後", True),
        ([{"op": "replace", "path": "/target_date_jst", "value": "invalid date"}], "2026-12-25", "午後", True),
        ([{"op": "replace", "path": "/time_filter", "value": "午前"}] * 2, "2026-12-25", "午後", True),
        ("malformed JSON", "2026-12-25", "午後", True),
        ("timeout", "2026-12-25", "午後", True),
        (None, "2026-12-25", "午後", True),
    ],
)
def test_dst_background_model_patch_or_regex_fallback(monkeypatch, response, date, period, has_company):
    message = "午後の株式会社サンプルとの面接"
    if response is None:
        monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    else:
        monkeypatch.setenv("OPENCODE_GO_API_KEY", "go-test-key")
    plugin = load_plugin("secretary_router")
    initial, _ = plugin._DST.begin(LANE, NOW)
    assert plugin._DST.apply_user(initial, {"target_date_jst": "2026-12-25", "time_filter": "午前"})
    ticket, previous = plugin._DST.begin(LANE, NOW, message)
    calls = []

    def urlopen(request, *, timeout):
        calls.append((request, timeout))
        if response == "timeout":
            raise TimeoutError
        content = response if isinstance(response, str) else json.dumps(response)
        return BytesIO(json.dumps({
            "choices": [{"finish_reason": "stop", "message": {"content": content}}],
        }).encode())

    monkeypatch.setattr(classifier.urllib.request, "urlopen", urlopen)
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        plugin._schedule_extraction(ticket, message, previous)
    state = plugin._DST.snapshot(LANE)
    assert (state.target_date_jst, state.time_filter) == (date, period)
    assert state.company_candidates == ((dst.Company("株式会社サンプル", "user", "confirmed"),) if has_company else ())
    if response is None:
        assert calls == []
    else:
        [(request, timeout)] = calls
        assert timeout == 6.0
        assert request.full_url == "https://opencode.ai/zen/go/v1/chat/completions"
        headers = {name.lower(): value for name, value in request.header_items()}
        assert headers["authorization"] == "Bearer go-test-key"
        assert headers["user-agent"] == "HermesSecretary-DST/1.0"
        assert headers["x-opencode-session"]
        payload = json.loads(request.data)
        assert payload["model"] == "hy4-flash"
        assert payload["reasoning_effort"] == "none"
        assert payload["response_format"] == {
            "type": "json_schema",
            "json_schema": {"name": "dst_patch", "strict": True, "schema": classifier._DST_PATCH_SCHEMA},
        }
        assert json.loads(payload["messages"][1]["content"]) == {
            "message": message,
            "received_at_jst": NOW.astimezone(dst.JST).isoformat(),
            "received_weekday_jst": "水曜日",
            "history": [],
            "state": {"target_date_jst": "2026-12-25", "time_filter": "午前", "company_candidates": []},
        }


def test_dst_structured_response_schema_constrains_patch_operations():
    schema = classifier._DST_PATCH_SCHEMA
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    assert validator.is_valid([])
    assert validator.is_valid([
        {"op": "add", "path": "/target_date_jst", "value": None},
        {"op": "replace", "path": "/time_filter", "value": "午後"},
        {"op": "remove", "path": "/company_candidates"},
    ])
    assert validator.is_valid([{"op": "replace", "path": "/company_candidates", "value": ["株式会社サンプル"]}])
    for operation in (
        {"op": "move", "path": "/time_filter", "value": "午前"},
        {"op": "remove", "path": "/event_refs"},
        {"op": "remove", "path": "/time_filter", "value": None},
        {"op": "replace", "path": "/target_date_jst", "value": "明日"},
        {"op": "replace", "path": "/time_filter", "value": "終日"},
        {"op": "add", "path": "/company_candidates", "value": [42]},
        {"op": "add", "path": "/company_candidates", "value": ["株式会社サンプル"] * 11},
    ):
        assert not validator.is_valid([operation])


@pytest.mark.parametrize("names", [(), ("株式会社サンプル",), ("株式会社サンプル", "合同会社候補")])
def test_research_handoff_without_company_in_transcript(monkeypatch, names):
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    plugin = load_plugin("secretary_router")
    monkeypatch.setattr(plugin, "_schedule_extraction", lambda *_: None)
    jobs = []
    active = "calendar"
    plugin.configure(decider=lambda *_, **__: decision(active), dispatcher=jobs.append)
    for i in range(7):
        assert plugin._post_gateway_admission(**hook_event(f"無関係な発言 {i}")) == {"action": "handled"}
    assert plugin._DST.apply_events(jobs[-1].ticket, [row(f"{name} 面接", i + 15) for i, name in enumerate(names)])
    active = "researcher"
    assert plugin._post_gateway_admission(**hook_event("その会社の主力製品は？")) == {"action": "handled"}
    job = jobs[-1]
    assert "無関係な発言" in job.conversation_hint
    assert all(name not in job.conversation_hint for name in names)
    assert job.public_company == (names[0] if len(names) == 1 else "")
    assert job.clarify_company is (len(names) > 1)
    if job.clarify_company:
        sent = []
        plugin.run_job(job, messenger=object(), poster=SimpleNamespace(post=lambda **kw: sent.append(kw)))
        assert "候補が複数" in sent[0]["text"]


@pytest.mark.skipif(os.name == "nt", reason="OCI file permissions")
def test_calendar_job_ingests_private_events_separately_from_reply(monkeypatch):
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    plugin = load_plugin("secretary_router")
    monkeypatch.setattr(plugin, "_schedule_extraction", lambda *_: None)
    jobs = []
    plugin.configure(decider=lambda *_, **__: decision("calendar"), dispatcher=jobs.append)
    plugin._post_gateway_admission(**hook_event("予定"))
    job = jobs[0]
    seen = []

    def send(**kwargs):
        path = kwargs["calendar_event_file"]
        seen.append(path)
        assert path.stat().st_mode & 0o777 == 0o600
        monkeypatch.setenv(EVENT_FILE, str(path))
        monkeypatch.setenv(JOB_ID, kwargs["calendar_job_id"])
        write_event("calendar_list_events", {"status": "completed", "items": [{
            "external_event_id": "id", "reference_id": None, "summary": "株式会社サンプル 面接",
            "start_at": "2026-12-24T15:00:00+09:00", "end_at": "2026-12-24T16:00:00+09:00",
            "description": "never exported",
        }]})
        assert "never exported" not in path.read_text(encoding="utf-8")
        assert read_events(path, "wrong-job") is None
        return {"success": True, "output": "午後に候補が1件あります"}

    plugin.run_job(job, messenger=SimpleNamespace(send=send))
    assert not seen[0].exists()
    assert job.reply_slot.text == "午後に候補が1件あります"
    assert plugin._DST.snapshot(LANE).company_candidates[0].name == "株式会社サンプル"


def test_specialist_messenger_passes_ipc_only_to_intended_child(tmp_path):
    calls = []

    def runner(argv, **kwargs):
        calls.append(kwargs)
        return {"output": "ok", "success": True}

    messenger = SpecialistMessenger.from_environment(runner=runner, caller_profile_id="router")
    messenger.send(target="calendar", message="予定", calendar_event_file=tmp_path / "ipc", calendar_job_id="id")
    messenger.send(target="researcher", message="調査", public_search_company="")
    assert calls[0]["child_env"] == {EVENT_FILE: str(tmp_path / "ipc"), JOB_ID: "id"}
    assert calls[1]["child_env"] == {"HERMES_ROUTER_PUBLIC_COMPANY": ""}


@pytest.mark.parametrize("detail_tool", ["calendar_get_event", "calendar_resolve_reference"])
def test_calendar_ipc_narrows_after_a_later_single_event(detail_tool, tmp_path):
    path = tmp_path / "events.jsonl"
    job = "job"
    morning = row("株式会社午前テスト 面接", 10)
    afternoon = row("合同会社午後テスト 面接")

    def write(*calls):
        path.write_text("".join(
            json.dumps({"job_id": job, "tool": tool, "events": events}) + "\n" for tool, events in calls
        ), encoding="utf-8")

    listing = ("calendar_list_events", [morning, afternoon])
    detail = (detail_tool, [afternoon])
    write(listing, detail)
    rows = read_events(path, job)
    assert rows == [afternoon]
    store = dst.Store()
    ticket, _ = store.begin(LANE, NOW)
    assert store.apply_events(ticket, rows)
    assert dst.supplements(store.snapshot(LANE), "その会社の主力製品は？", "researcher") == (
        "公開社名: 合同会社午後テスト"
    )
    write(detail, listing, (detail_tool, []))
    assert read_events(path, job) == [morning, afternoon]
    revised = {**afternoon, "title": "合同会社改訂 面接"}
    write(listing, detail, ("calendar_get_event", [morning]), ("calendar_get_event", [revised]))
    rows = read_events(path, job)
    assert rows == [revised, morning]
    assert store.apply_events(ticket, rows)
    assert len(store.snapshot(LANE).company_candidates) == 2
    write(listing, (detail_tool, [{"event_id": []}]))
    assert read_events(path, job) is None


def test_demo_only_keeps_configured_candidates(monkeypatch, tmp_path):
    path = tmp_path / "router.yml"
    path.write_text("candidates: {general: General, calendar: Calendar, mail: Mail}", encoding="utf-8")
    monkeypatch.setattr(router_config, "DEFAULT_CONFIG_PATH", path)
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    assert load_router_config().candidates == {"general": "General", "calendar": "Calendar"}
    assert "mail" in load_router_config(path).candidates
    path.write_text("candidates: {}", encoding="utf-8")
    assert load_router_config().candidates == {}


def test_demo_config_and_research_tool_guard_are_fail_closed(monkeypatch):
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    config = load_router_config()
    assert tuple(config.candidates) == ("general", "calendar", "researcher")
    assert (config.initial_threshold, config.switch_threshold, config.domain_change_threshold,
            config.domain_change_target_threshold, config.timeout_seconds) == (0.6, 0.8, 0.8, 0.6, 3)
    settings = RuntimeSettings(discord_guild_id="guild", general_channel_id="general", calendar_channel_id="calendar")
    assert render_profile_configs(settings)["researcher"]["toolsets"] == ["hermes-cli", "web"]
    assert "web" in render_gateway_config(settings)["agent"]["disabled_toolsets"]
    plugin = load_plugin("secretary_router")
    monkeypatch.setenv("HERMES_ROUTER_PUBLIC_COMPANY", "株式会社サンプル")
    assert plugin._pre_tool_call(tool_name="web_search", args={"query": "株式会社サンプル 主力製品 公式"}) is None
    for query in ("株式会社サンプル 15:00", "株式会社サンプル 応募予定", "株式会社サンプル id-15", ""):
        assert plugin._pre_tool_call(tool_name="web_search", args={"query": query})["action"] == "block"
    assert plugin._pre_tool_call(tool_name="browser", args={})["action"] == "block"
    assert plugin._pre_tool_call(tool_name="web_search", args={"query": "株式会社サンプル", "id": "private"})
    monkeypatch.setenv("HERMES_ROUTER_PUBLIC_COMPANY", "")
    assert plugin._pre_tool_call(tool_name="web_search", args={"query": "株式会社サンプル"})["action"] == "block"


def test_discord_signature_signed_final_chunk_only_and_never_stored():
    plugin = load_plugin("secretary_router")
    calls = []
    poster = plugin.HermesSendPoster(runner=lambda argv: calls.append(argv[-1]))
    original = "文" * plugin.DISCORD_CHUNK_CHARS + "\n終わり"
    slot = plugin.TurnEntry("assistant", "calendar", None, max_chars=6000)
    job = plugin.RouteJob(target="calendar", message="予定", platform="discord", chat_id="c",
                          thread_id="t", decision=decision("calendar"), reply_slot=slot)
    plugin.run_job(job, messenger=SimpleNamespace(send=lambda **kw: {"success": True, "output": original}), poster=poster)
    assert calls == ["文" * plugin.DISCORD_CHUNK_CHARS, "終わり\n-# generated by Calendar"]
    assert slot.text == original
    assert strip_own_bot_signature(calls[-1], is_own_bot=True) == "終わり"
    assert strip_own_bot_signature(calls[-1], is_own_bot=False) == calls[-1]
    assert strip_own_bot_signature(calls[-1] + "\n続き", is_own_bot=True) == calls[-1] + "\n続き"
    assert sign_final_chunk([], profile="General", limit=1900) == []
    assert sign_final_chunk(["先頭", "回答"], profile="General", limit=1900) == [
        "先頭", "回答\n-# generated by General",
    ]
    plugin.run_job(job, messenger=SimpleNamespace(send=lambda **kw: {"success": False}), poster=poster)
    assert "generated by" not in calls[-1]


def test_admitted_image_reaches_gemini_and_the_calendar_cli(monkeypatch, tmp_path):
    monkeypatch.delenv("HERMES_INTERVIEW_DEMO", raising=False)
    plugin = load_plugin("secretary_router")
    image = tmp_path / "calendar.png"
    image.write_bytes(b"calendar-image")
    requests, jobs, commands = [], [], []

    def create(**request):
        requests.append(request)
        return {"answers": {"route": {
            "choice": "calendar", "probabilities": {"calendar": 0.95, "general": 0.05}, "confidence": 0.95,
        }}}

    sdk = SimpleNamespace(decisions=SimpleNamespace(create=create))
    monkeypatch.setattr(classifier, "classifier_from_environment", lambda config: GeminiDecisionClient(
        model=config.model, sdk_client=sdk,
    ))
    messenger = SpecialistMessenger(
        caller_profile_id="router",
        runner=lambda argv, **kwargs: commands.append(argv) or SimpleNamespace(
            returncode=0, stdout="予定", stderr="",
        ),
    )
    monkeypatch.setattr(plugin, "default_messenger", lambda: messenger)
    plugin.configure(dispatcher=jobs.append)

    assert plugin._post_gateway_admission(**hook_event(""), media_paths=[image]) == {"action": "handled"}
    [job] = jobs
    plugin.run_job(job)
    [request] = requests
    [text, attachment] = request["input"]
    assert text == {"type": "text", "text": plugin.IMAGE_ONLY_MESSAGE}
    assert attachment["type"] == "image"
    [argv] = commands
    assert argv[argv.index("--image"):] == ["--image", str(image.resolve())]


def test_fake_calendar_fixture_is_readable_each_process_and_mutations_unregistered(monkeypatch, tmp_path):
    from _support import prepend_tool_path
    from test_hermes_plugins import _install_registry_helpers

    _install_registry_helpers(monkeypatch)
    prepend_tool_path("Calendar-agent")
    fixture = tmp_path / "fictional.json"
    fixture.write_text(json.dumps([{"day_offset": 1, "start": "15:00", "end": "15:30", "title": "架空の予定"}]))
    monkeypatch.setenv("CALENDAR_PROVIDER", "fake")
    monkeypatch.setenv("CALENDAR_FAKE_FIXTURE_PATH", str(fixture))
    monkeypatch.setenv("CALENDAR_OWNER_ID", "owner")
    monkeypatch.setenv("CALENDAR_READ_ONLY", "1")
    monkeypatch.setenv("CALENDAR_REFERENCE_DB", ":memory:")
    monkeypatch.delenv(EVENT_FILE, raising=False)
    for _ in range(2):
        plugin = load_plugin("secretary_calendar")
        names = []
        plugin.register(SimpleNamespace(
            register_tool=lambda registered=names, **kwargs: registered.append(kwargs["name"])
        ))
        assert "calendar_create_event" not in names
        assert "calendar_list_events" in names
        assert "【架空デモ】架空の予定" in plugin._handle("calendar_list_events", {})
        assert "read-only" in plugin._handle("calendar_create_event", {})
    fixture.write_text('[{"day_offset": 2}]')
    plugin._toolset.cache_clear()
    assert "Invalid Calendar fixture event fields" in plugin._handle("calendar_list_events", {})
