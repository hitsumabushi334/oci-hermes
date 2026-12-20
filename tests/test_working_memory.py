from __future__ import annotations

import json
import os
from copy import deepcopy

import pytest

from router_layer import working_memory as wm


def example():
    return {
        "entities": [
            {"id": "lab", "type": "organization", "name": "研究室"},
            {"id": "trip", "type": "event", "name": "学会出張", "attributes": {
                "date": "2026-12-22", "time": "15:00", "start_at": "2026-12-22T15:00:00+09:00",
                "place/name": "京都", "tags": ["研究", "旅行"],
            }},
        ],
        "relations": [{"source": "trip", "relation": "organized_by", "target": "lab"}],
        "focus": ["trip", "lab"],
        "current_goal": "学会の旅程を決める",
    }


def test_focused_entity_can_be_corrected_and_cancelled_atomically():
    memory = example()
    corrected = wm.apply_patch(memory, json.dumps([
        {"op": "replace", "path": "/entities/1/attributes/place~1name", "value": "大阪"},
        {"op": "replace", "path": "/current_goal", "value": "大阪への移動を手配"},
    ]))
    assert corrected["entities"][1]["attributes"]["place/name"] == "大阪"
    assert memory["entities"][1]["attributes"]["place/name"] == "京都"
    cancelled = wm.apply_patch(corrected, json.dumps([
        {"op": "remove", "path": "/entities/1"},
        {"op": "remove", "path": "/relations/0"},
        {"op": "remove", "path": "/focus/0"},
        {"op": "replace", "path": "/current_goal", "value": None},
    ]))
    assert cancelled["entities"] == [memory["entities"][0]]
    assert cancelled["relations"] == [] and cancelled["focus"] == ["lab"]
    assert cancelled["current_goal"] is None


@pytest.mark.parametrize("op", [
    {"op": "replace", "path": "/entities/1/attributes/date", "value": "2026-02-30"},
    {"op": "replace", "path": "/entities/1/attributes/time", "value": "15:00\n"},
    {"op": "replace", "path": "/entities/1/attributes/time", "value": "24:00"},
    {"op": "replace", "path": "/entities/1/attributes/start_at", "value": "2026-12-22T15:00:00"},
    {"op": "replace", "path": "/entities/1/attributes/start_at", "value": "2026-12-22T15:00:00+01:99"},
    {"op": "replace", "path": "/entities/1/id", "value": "lab"},
    {"op": "replace", "path": "/focus/0", "value": "missing"},
    {"op": "replace", "path": "/relations/0/target", "value": "missing"},
    {"op": "remove", "path": "/entities/1"},
    {"op": "add", "path": "/classification", "value": "PUBLIC"},
    {"op": "add", "path": "/entities/1/owner", "value": "different-owner"},
    {"op": "add", "path": "/focus/99", "value": "trip"},
    {"op": "replace", "path": "/entities/1/attributes/place~2name", "value": "大阪"},
    {"op": "remove", "path": "/current_goal"},
    {"op": "replace", "path": "/entities/1/name", "value": "RESTRICTED: confidential"},
    {"op": "add", "path": "/entities/1/attributes/password", "value": "example-not-a-secret"},
])
def test_invalid_patch_preserves_all_prior_state(op):
    memory = example()
    original = deepcopy(memory)
    with pytest.raises(ValueError):
        wm.apply_patch(memory, json.dumps([
            {"op": "replace", "path": "/current_goal", "value": "new goal"}, op,
        ]))
    assert memory == original


def test_database_compare_and_swap_is_atomic_and_namespaced(tmp_path):
    path = tmp_path / "memory.db"
    lane = ("owner", "discord", "chat", "thread")
    store, concurrent = wm.Store(path), wm.Store(path)
    try:
        assert store.snapshot(lane) == concurrent.snapshot(lane) == (0, wm.empty_memory())
        assert store.commit(lane, 0, example())
        assert not concurrent.commit(lane, 0, wm.empty_memory())
        assert concurrent.snapshot(lane) == (1, example())
        assert concurrent.snapshot(("other-owner", *lane[1:])) == (0, wm.empty_memory())
        assert concurrent.snapshot((*lane[:3], "other-thread")) == (0, wm.empty_memory())
        with pytest.raises(ValueError):
            concurrent.commit(lane, 1, dict(example(), focus=["missing"]))
        assert store.snapshot(lane) == (1, example())
        assert concurrent.commit(lane, 1, wm.empty_memory())
        assert not store.commit(lane, 1, example())
    finally:
        store.close()
        concurrent.close()
    reopened = wm.Store(path)
    try:
        assert reopened.snapshot(lane) == (2, wm.empty_memory())
        if os.name != "nt":
            assert path.stat().st_mode & 0o777 == 0o600
    finally:
        reopened.close()
