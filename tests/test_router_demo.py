from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from threading import Event
from types import SimpleNamespace

import pytest
from _support import load_plugin
from jsonschema import Draft202012Validator

from router_layer import GeminiDecisionClient, RoutingDecision, dst, load_router_config, working_memory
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
def test_model_only_date_change_drops_company_from_previous_scope(calendar_first, monkeypatch):
    plugin = load_plugin("secretary_router")
    store = plugin._DST
    first, _ = store.begin(LANE, NOW)
    assert store.apply_user(first, {
        "target_date_jst": "2026-12-24",
        "company_candidates": (dst.Company("株式会社旧名", "user", "confirmed"),),
    })
    assert store.apply_events(first, [row("株式会社旧名 面接")])
    message = "前回の予定の翌日にずらしてください"
    assert dst.extract_user_patch(message, NOW) == {}
    second, previous = store.begin(LANE, NOW, message)
    new_event = row("株式会社新名 面接")
    new_event["start_jst"] = "2026-12-25T15:00:00+09:00"
    new_event["end_jst"] = "2026-12-25T15:30:00+09:00"
    if calendar_first:
        assert store.apply_events(second, [new_event])
    patch = [
        {"op": "add", "path": "/entities/-", "value": {
            "id": "e1", "type": "event", "name": "予定",
            "attributes": {"date": "2026-12-25", "calendar_scope": True},
        }},
        {"op": "add", "path": "/focus/-", "value": "e1"},
    ]
    monkeypatch.setattr(plugin, "request_dst_patch", lambda _: json.dumps(patch))
    plugin._extract_working_memory(plugin.DialogueTurn(second, previous, message), "変更しました", [], None)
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
    monkeypatch.delenv("HERMES_OPENCODEX_KEY", raising=False)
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
        assert not running.is_set()
        assert not done.is_set()
        assert "supplement" not in kwargs
        return decision("general")

    monkeypatch.setattr(dst, "extract_user_patch", blocked_extraction)
    plugin.configure(decider=decide)
    try:
        assert plugin._post_gateway_admission(**hook_event("明日の予定")) is None
        assert not running.is_set()
        plugin._post_llm_call(user_message="明日の予定", assistant_response="予定を確認します")
        assert running.wait(3)
    finally:
        release.set()
        assert done.wait(3)


def test_dst_service_resolves_opencode_go_hy4_flash_via_opencodex():
    assert resolve_service_model_block("dst") == {
        "default": "opencode-go/hy4-flash",
        "provider": "opencodex",
        "base_url": "http://127.0.0.1:10100/v1",
        "api_mode": "codex_responses",
    }


def test_dst_never_sends_restricted_message_or_retained_state(monkeypatch):
    plugin = load_plugin("secretary_router")
    calls = []
    monkeypatch.setattr(plugin, "request_dst_patch", calls.append)
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        first_message = "RESTRICTED: 株式会社サンプルとの面接"
        ticket, previous = plugin._DST.begin(LANE, NOW, first_message)
        plugin._schedule_extraction(plugin.DialogueTurn(ticket, previous, first_message), "了解", [])
        worker.submit(lambda: None).result()
        followup = "午後だけ"
        ticket, previous = plugin._DST.begin(LANE, NOW, followup)
        assert previous.company_candidates == (dst.Company("株式会社サンプル", "user", "confirmed"),)
        plugin._schedule_extraction(plugin.DialogueTurn(ticket, previous, followup), "了解", [])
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
            plugin._schedule_extraction(plugin.DialogueTurn(ticket, previous, message), "了解", [])
            worker.submit(lambda: None).result()
    [payload] = calls
    assert payload["latest_user_input"] == "同じ日の予定は？"
    assert payload["working_memory"] == working_memory.empty_memory()
    state = plugin._DST.snapshot(LANE)
    assert (state.target_date_jst, state.time_filter, state.company_candidates) == ("2026-12-24", "午後", ())


@pytest.mark.parametrize(
    ("messages", "chars", "expected"),
    [
        (2, 100, ({"role": "user", "text": "予定一覧を教えて"}, {"role": "assistant", "text": "1件目、2件目"})),
        (4, 10, ({"role": "user", "text": "予定一"}, {"role": "assistant", "text": "1件目、2件目"})),
    ],
)
def test_dst_sends_only_bounded_prior_history_after_reply(monkeypatch, messages, chars, expected):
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
            plugin.TurnEntry("assistant", "general", "RESTRICTED (outside the DST history)", max_chars=100, lane=LANE),
            plugin.TurnEntry("user", None, "予定一覧を教えて", max_chars=100, lane=LANE, recorded_at=NOW),
            plugin.TurnEntry("assistant", "calendar", "1件目、2件目", max_chars=100, lane=LANE, recorded_at=NOW),
            plugin.TurnEntry("assistant", "general", None, max_chars=100, lane=LANE),
        ))
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        plugin._post_gateway_admission(**event)
        plugin._post_llm_call(user_message=event["text"], assistant_response="回答")
    [payload] = calls
    assert payload["latest_user_input"] == event["text"]
    assert payload["recent_history"] == tuple(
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
        state.transcript.append(plugin.TurnEntry("assistant", "calendar", "予定: RESTRICTED", max_chars=3, lane=LANE))
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        plugin._post_gateway_admission(**event)
        plugin._post_llm_call(user_message=event["text"], assistant_response="回答")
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

        def finish(message, response):
            if target == "general":
                plugin._post_llm_call(user_message=message, assistant_response=response)
            else:
                plugin.run_job(jobs[-1], messenger=SimpleNamespace(
                    check=lambda *a, **kw: None, send=lambda **kw: {"success": True, "output": response},
                ))
            worker.submit(lambda: None).result()

        finish(restricted, reply)
        plugin._post_gateway_admission(**hook_event(clean))
        assert not plugin._DST.snapshot(LANE).contains_restricted
        with plugin._STATE_LOCK:
            transcript = [entry for entry in plugin._thread_state(key, config).transcript if entry.text]
            assert [(entry.text, entry.restricted) for entry in transcript[-2:]] == [(reply, True), (clean, False)]
        plugin._post_gateway_admission(**hook_event("午後だけ"))
        finish("午後だけ", "午後を確認します")
        assert calls == []
        for i in range(2 * config.handoff_max_messages):
            plugin._post_gateway_admission(**hook_event(f"予定の確認 {i}"))
        plugin._post_gateway_admission(**hook_event("同じ日の予定は？"))
        finish("同じ日の予定は？", "確認します")
    [payload] = calls
    assert payload["latest_user_input"] == "同じ日の予定は？"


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
        plugin._schedule_extraction(plugin.DialogueTurn(ticket, previous, message), "了解", [])
    state = plugin._DST.snapshot(LANE)
    assert (state.target_date_jst, state.time_filter) == ("2026-12-24", "午後")


@pytest.mark.parametrize(
    ("response", "date", "period", "has_company"),
    [
        ([
            {"op": "add", "path": "/entities/-", "value": {
                "id": "e1", "type": "event", "name": "面接",
                "attributes": {"date": "2026-12-27", "calendar_scope": True},
            }},
            {"op": "add", "path": "/entities/-", "value": {
                "id": "e2", "type": "organization", "name": "株式会社サンプル",
            }},
            {"op": "replace", "path": "/focus", "value": ["e1", "e2"]},
        ], "2026-12-27", None, True),
        ([], "2026-12-25", None, False),
        ([
            {"op": "replace", "path": "/current_goal", "value": "interview"},
            {"op": "add", "path": "/event_refs", "value": []},
        ], "2026-12-25", None, False),
        ([{"op": "test", "path": "/current_goal", "value": "午後"}], "2026-12-25", None, False),
        ([{"op": "replace", "path": "/focus", "value": ["missing"]}], "2026-12-25", None, False),
        ("malformed JSON", "2026-12-25", None, False),
        ("truncated", "2026-12-25", None, False),
        ("timeout", "2026-12-25", "午後", True),
        (None, "2026-12-25", "午後", True),
    ],
)
def test_dst_background_model_patch_or_regex_fallback(monkeypatch, response, date, period, has_company):
    message = "午後の株式会社サンプルとの面接"
    if response is None:
        monkeypatch.delenv("HERMES_OPENCODEX_KEY", raising=False)
    else:
        monkeypatch.setenv("HERMES_OPENCODEX_KEY", "local-test-key")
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
        if response == "truncated":
            content = '[{"op":"replace","path":"/current_goal","value":"面接対策"}]'
        return BytesIO(json.dumps({
            "choices": [{"finish_reason": "length" if response == "truncated" else "stop", "message": {"content": content}}],
        }).encode())

    monkeypatch.setattr(classifier.urllib.request, "urlopen", urlopen)
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        plugin._schedule_extraction(plugin.DialogueTurn(ticket, previous, message), "確認しました", [])
    state = plugin._DST.snapshot(LANE)
    assert (state.target_date_jst, state.time_filter) == (date, period)
    assert state.company_candidates == ((dst.Company("株式会社サンプル", "user", "confirmed"),) if has_company else ())
    version, memory = plugin._MEMORY.snapshot(LANE)
    if date == "2026-12-27":
        assert version == 1 and memory["focus"] == ["e1", "e2"]
    else:
        assert (version, memory) == (0, working_memory.empty_memory())
    if response is None:
        assert calls == []
    else:
        [(request, timeout)] = calls
        assert timeout == 6.0
        assert request.full_url == "http://127.0.0.1:10100/v1/chat/completions"
        headers = {name.lower(): value for name, value in request.header_items()}
        assert headers["authorization"] == "Bearer local-test-key"
        assert headers["user-agent"] == "HermesSecretary-DST/1.0"
        assert headers["x-opencode-session"]
        payload = json.loads(request.data)
        assert payload["model"] == "opencode-go/hy4-flash"
        assert payload["reasoning_effort"] == "none"
        assert payload["response_format"] == {
            "type": "json_schema",
            "json_schema": {"name": "dst_patch", "strict": True, "schema": classifier._DST_PATCH_SCHEMA},
        }
        assert json.loads(payload["messages"][1]["content"]) == {
            "latest_user_input": message,
            "agent_reply": "確認しました",
            "recent_history": [],
            "tool_results": [],
            "received_at_jst": NOW.astimezone(dst.JST).isoformat(),
            "received_weekday_jst": "水曜日",
            "working_memory": working_memory.empty_memory(),
        }


def test_general_dst_runs_after_final_reply_and_uses_only_same_owner_history(monkeypatch):
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    plugin = load_plugin("secretary_router")
    plugin.configure(decider=lambda *_, **__: decision("general"))
    calls = []
    started, release = Event(), Event()

    def request(payload):
        calls.append(payload)
        if payload["latest_user_input"] == "前者について調べて":
            started.set()
            assert release.wait(3)
        return '[{"op":"replace","path":"/current_goal","value":"研究テーマの検討"}]'

    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        monkeypatch.setattr(plugin, "request_dst_patch", request)
        try:
            plugin._post_gateway_admission(**hook_event("候補は変分法と数値解析です"))
            assert calls == []
            plugin._post_llm_call(user_message="候補は変分法と数値解析です", assistant_response="両方を比較できます")
            worker.submit(lambda: None).result(timeout=3)
            assert len(calls) == 1
            event = hook_event("別ユーザーのメッセージ")
            event["source"]["user_id"] = "another-owner"
            plugin._post_gateway_admission(**event)
            plugin._post_gateway_admission(**hook_event("前者について調べて"))
            assert len(calls) == 1
            plugin._post_llm_call(
                user_message="前者について調べて", assistant_response="変分法を調べます",
                conversation_history=[
                    {"role": "user", "content": "前者について調べて"},
                    {"role": "tool", "name": "terminal", "content": "raw result not sent"},
                    {"role": "tool", "name": "calendar_list_events", "content": json.dumps({
                        "status": "completed", "items": [{
                            "summary": "研究会議", "description": "private notes", "external_event_id": "tool-id",
                            "start_at": "2026-12-22T15:00:00+09:00", "end_at": "2026-12-22T16:00:00+09:00",
                        }],
                    })},
                ],
            )
            assert started.wait(3)
            assert calls[1]["agent_reply"] == "変分法を調べます"
            assert calls[1]["latest_user_input"] == "前者について調べて"
            user_turn, reply_turn = calls[1]["recent_history"]
            assert tuple({k: v for k, v in turn.items() if k != "timestamp_jst"}
                         for turn in (user_turn, reply_turn)) == (
                {"role": "user", "text": "候補は変分法と数値解析です"},
                {"role": "assistant", "text": "両方を比較できます"},
            )
            assert user_turn["timestamp_jst"] == calls[0]["received_at_jst"]
            assert datetime.fromisoformat(reply_turn["timestamp_jst"]).utcoffset() == dst.JST.utcoffset(NOW)
            assert calls[1]["working_memory"]["current_goal"] == "研究テーマの検討"
            assert calls[1]["tool_results"] == [{
                "title": "研究会議", "start_jst": "2026-12-22T15:00:00+09:00",
                "end_jst": "2026-12-22T16:00:00+09:00",
            }]
        finally:
            release.set()


def test_dst_newer_turn_prevents_inflight_patch_from_overwriting_memory(monkeypatch):
    plugin = load_plugin("secretary_router")
    started, release = Event(), Event()

    def request(payload):
        goal = payload["latest_user_input"]
        if goal == "old":
            started.set()
            assert release.wait(3)
        return json.dumps([{"op": "replace", "path": "/current_goal", "value": goal}])

    monkeypatch.setattr(plugin, "request_dst_patch", request)
    with ThreadPoolExecutor(max_workers=2) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        try:
            old, previous = plugin._DST.begin(LANE, NOW)
            plugin._schedule_extraction(plugin.DialogueTurn(old, previous, "old"), "first reply", [])
            assert started.wait(3)
            new, previous = plugin._DST.begin(LANE, NOW)
            plugin._extract_working_memory(plugin.DialogueTurn(new, previous, "new"), "reply", [], None)
        finally:
            release.set()
    version, memory = plugin._MEMORY.snapshot(LANE)
    assert version == 1 and memory["current_goal"] == "new"


def test_general_dst_requires_the_bound_actor_in_a_shared_thread(monkeypatch):
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    plugin = load_plugin("secretary_router")
    plugin.configure(decider=lambda *_, **__: decision("general"))
    event = hook_event("同じ入力")
    plugin._post_gateway_admission(**event)
    event["source"]["user_id"] = "other-owner"
    plugin._post_gateway_admission(**event)
    calls = []
    monkeypatch.setattr(plugin, "_schedule_extraction", lambda *args, **__: calls.append(args))
    plugin._post_llm_call(user_message="同じ入力", assistant_response="未特定の回答")
    assert calls == []
    monkeypatch.setitem(sys.modules, "gateway.session_context", SimpleNamespace(
        bound_session_key=lambda: event["session_key"],
        bound_session_env=lambda _: LANE[0],
    ))
    plugin._post_llm_call(user_message="同じ入力", assistant_response="本人への回答")
    [(turn, reply, facts)] = calls
    assert turn.ticket.lane == LANE
    assert reply == "本人への回答" and facts == []


@pytest.mark.parametrize("protected", ["reply", "history", "tool", "secret", "media", "tool_media"])
def test_dst_blocks_protected_context_and_keeps_prior_database_state(monkeypatch, protected):
    plugin = load_plugin("secretary_router")
    calls = []
    monkeypatch.setattr(plugin, "request_dst_patch", calls.append)
    memory = dict(working_memory.empty_memory(), current_goal="retained")
    assert plugin._MEMORY.commit(LANE, 0, memory)
    ticket, previous = plugin._DST.begin(LANE, NOW)
    turn = plugin.DialogueTurn(
        ticket, previous, "api_key: example-not-a-secret" if protected == "secret" else "message",
        None if protected == "history" else (),
    )
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        plugin._schedule_extraction(
            turn, {
                "reply": "RESTRICTED reply", "media": "reply\nMEDIA:/local/attachment.pdf",
            }.get(protected, "reply"),
            [{"title": "RESTRICTED tool"}] if protected == "tool" else [{
                "title": "MEDIA:/local/attachment.pdf",
                "start_jst": "2026-12-24T15:00:00+09:00", "end_jst": "2026-12-24T16:00:00+09:00",
            }] if protected == "tool_media" else [],
        )
    assert calls == []
    assert plugin._MEMORY.snapshot(LANE) == (1, memory)


@pytest.mark.parametrize("related_scope, expected", [
    (None, "対象日 (JST): 2026-12-25\n時間帯: 午後"),
    (False, "対象日 (JST): 2026-12-25\n時間帯: 午後"),
    (True, None),
])
def test_empty_model_patch_restores_persisted_calendar_scope(monkeypatch, tmp_path, related_scope, expected):
    plugin = load_plugin("secretary_router")
    state_path = tmp_path / "state.db"
    monkeypatch.setenv("SECRETARY_ROUTER_STATE_DB", str(state_path))
    memory = dict(working_memory.empty_memory(), entities=[{
        "id": "event", "type": "event", "name": "面接",
        "attributes": {"date": "2026-12-25", "time_period": "午後", "calendar_scope": True},
    }], focus=["event"])
    if related_scope is not None:
        memory["entities"].append({
            "id": "related", "type": "event", "name": "関連イベント",
            "attributes": {"date": "2026-12-28", "calendar_scope": related_scope},
        })
        memory["focus"].insert(0, "related")
    store = working_memory.Store(tmp_path / "state.db.dst")
    try:
        assert store.commit(LANE, 0, memory)
    finally:
        store.close()

    monkeypatch.setattr(plugin, "request_dst_patch", lambda _: "[]")
    ticket, previous = plugin._DST.begin(LANE, NOW)
    message = "その日の面接を教えて"
    assert dst.supplements(previous, message, "calendar") is None
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        plugin._schedule_extraction(plugin.DialogueTurn(ticket, previous, message), "確認します", [])
    next_ticket, previous = plugin._DST.begin(LANE, NOW)
    assert next_ticket != ticket
    assert dst.supplements(previous, message, "calendar") == expected


def test_undecided_focused_dates_do_not_narrow_calendar_handoff(monkeypatch):
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    plugin = load_plugin("secretary_router")
    jobs = []
    plugin.configure(decider=lambda *_, **__: decision("calendar"), dispatcher=jobs.append)
    scopes = [
        {"id": "first", "type": "event", "name": "面接候補1",
         "attributes": {"date": "2026-12-25", "calendar_scope": True}},
        {"id": "second", "type": "event", "name": "面接候補2",
         "attributes": {"date": "2026-12-28", "calendar_scope": True}},
    ]
    monkeypatch.setattr(plugin, "request_dst_patch", lambda _: json.dumps([
        {"op": "replace", "path": "/entities", "value": scopes},
        {"op": "replace", "path": "/focus", "value": ["first", "second"]},
    ]))
    message = "面接の候補日は12月25日と12月28日で、まだ決めていません"
    ticket, previous = plugin._DST.begin(LANE, NOW, message)
    plugin._extract_working_memory(plugin.DialogueTurn(ticket, previous, message), "了解しました", [], None)
    assert plugin._MEMORY.snapshot(LANE)[1]["focus"] == ["first", "second"]
    assert plugin._post_gateway_admission(**hook_event("面接予定を確認して")) == {"action": "handled"}
    assert jobs[-1].supplement is None


def test_unrelated_focused_event_does_not_narrow_calendar_handoff(monkeypatch):
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    plugin = load_plugin("secretary_router")
    jobs = []
    plugin.configure(decider=lambda *_, **__: decision("calendar"), dispatcher=jobs.append)
    launch = {
        "id": "launch", "type": "event", "name": "製品発表", "attributes": {"date": "2026-12-25"},
    }
    monkeypatch.setattr(plugin, "request_dst_patch", lambda _: json.dumps([
        {"op": "replace", "path": "/entities", "value": [launch]},
        {"op": "replace", "path": "/focus", "value": ["launch"]},
    ]))
    message = "新製品は12月25日に発表される"
    ticket, previous = plugin._DST.begin(LANE, NOW, message)
    plugin._extract_working_memory(plugin.DialogueTurn(ticket, previous, message), "了解しました", [], None)
    assert plugin._MEMORY.snapshot(LANE)[1]["focus"] == ["launch"]
    assert plugin._post_gateway_admission(**hook_event("カレンダーの予定を確認して")) == {"action": "handled"}
    assert jobs[-1].supplement is None


def test_dst_structured_response_schema_constrains_patch_operations():
    schema = classifier._DST_PATCH_SCHEMA
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    assert validator.is_valid([])
    assert validator.is_valid([
        {"op": "add", "path": "/entities/-", "value": {"id": "e1", "type": "event", "name": "面接"}},
        {"op": "replace", "path": "/focus", "value": ["e1"]},
        {"op": "remove", "path": "/relations/0"},
    ])
    assert validator.is_valid([{"op": "add", "path": "/entities/0/attributes/a~1b", "value": True}])
    assert validator.is_valid([{"op": "replace", "path": "/current_goal", "value": None}])
    for operation in (
        {"op": "move", "path": "/focus", "value": "e1"},
        {"op": "remove", "path": "/event_refs"},
        {"op": "remove", "path": "/focus/0", "value": None},
        {"op": "replace", "path": "/target_date_jst", "value": "2026-12-22"},
        {"op": "replace", "path": "/current_goal", "value": []},
        {"op": "add", "path": "/entities/0/attributes/a~2b", "value": [42]},
        {"op": "add", "path": "/focus_extra", "value": ["e1"]},
    ):
        assert not validator.is_valid([operation])
    assert not validator.is_valid([{"op": "remove", "path": "/focus/0"}] * 51)


@pytest.mark.parametrize("names", [(), ("株式会社サンプル",), ("株式会社サンプル", "合同会社候補")])
def test_research_handoff_without_company_in_transcript(monkeypatch, names):
    monkeypatch.setenv("HERMES_INTERVIEW_DEMO", "1")
    plugin = load_plugin("secretary_router")
    monkeypatch.setattr(plugin, "_schedule_extraction", lambda *_, **__: None)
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
    calls, posted = [], []
    monkeypatch.setattr(plugin, "request_dst_patch", lambda payload: calls.append(payload) or "[]")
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

    def post(**kwargs):
        assert calls == []
        posted.append(kwargs["text"])

    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(plugin, "_EXTRACTOR", worker)
        plugin.run_job(job, messenger=SimpleNamespace(send=send), poster=SimpleNamespace(post=post))
    assert posted == ["午後に候補が1件あります"]
    [payload] = calls
    assert payload["agent_reply"] == posted[0]
    assert payload["tool_results"] == [{
        "title": "株式会社サンプル 面接", "start_jst": "2026-12-24T15:00:00+09:00",
        "end_jst": "2026-12-24T16:00:00+09:00",
    }]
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
    assert render_profile_configs(settings)["researcher"]["toolsets"] == ["hermes-cli", "secretary_escalation", "web"]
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
