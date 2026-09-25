from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).parents[1]


def _load_inventory() -> dict[str, Any]:
    expectations = ROOT / "policy" / "capability-expectations.yml"
    if expectations.is_file():
        loaded = yaml.safe_load(expectations.read_text(encoding="utf-8"))
    else:
        loaded = yaml.safe_load((ROOT / "config" / "toolsets.yml").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _profile_entries(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    for key in ("profiles", "profile_expectations", "capability_expectations", "profile_toolsets"):
        value = document.get(key)
        if isinstance(value, dict):
            return {str(name): entry for name, entry in value.items() if isinstance(entry, dict)}
    return {}


def _capabilities(document: dict[str, Any], profile_id: str) -> set[str]:
    profiles = _profile_entries(document)
    profile = profiles.get(profile_id, {})
    values = profile.get("allowed_capabilities")
    if values is None:
        if "allow" in profile:
            values = profile["allow"]
        elif "capabilities" in profile:
            values = profile["capabilities"]
    if values is None and isinstance(profile.get("expected_tools"), dict):
        values = [
            name for name, enabled in profile["expected_tools"].items() if enabled is True
        ]
    if not isinstance(values, list):
        return set()

    catalog = document.get("toolset_catalog", {})
    result: set[str] = set()
    for raw in values:
        value = str(raw).strip()
        if not value:
            continue
        entry = catalog.get(value) if isinstance(catalog, dict) else None
        if isinstance(entry, dict):
            value = str(entry.get("plugin", value)).strip() or value
        if value in {"secretary_current_datetime", "time"}:
            value = "secretary_time"
        if value.startswith("schedule.") or value == "calendar":
            value = "secretary_calendar"
        if value.startswith("mail.") or value == "gmail":
            value = "gmail"
        if value.startswith("kanban."):
            value = "kanban"
        if value == "discussion.moa":
            value = "moa"
        result.add(value)

    temporal_tools = profile.get("temporal_tools", [])
    if isinstance(temporal_tools, list) and "secretary_current_datetime" in temporal_tools:
        result.add("secretary_time")
    return result


def test_profile_capabilities_respect_domain_boundaries() -> None:
    document = _load_inventory()
    calendar = _capabilities(document, "calendar")
    mail = _capabilities(document, "mail")
    researcher = _capabilities(document, "researcher")
    discussion_moa = _capabilities(document, "discussion_moa")
    general = _capabilities(document, "general")
    bot_admin = _capabilities(document, "bot_admin")
    pi = _capabilities(document, "pi")

    assert {"secretary_calendar", "secretary_time"} <= calendar
    assert not calendar & {"gmail", "secretary_mail", "terminal", "browser", "web", "ops", "secretary_ops"}
    assert {"gmail", "secretary_time"} <= mail
    assert not mail & {"secretary_calendar", "calendar"}
    assert not researcher & {"secretary_calendar", "calendar", "gmail", "secretary_mail"}
    assert discussion_moa <= {"moa", "mixture_of_agents"}
    assert "secretary_calendar" not in general
    assert "secretary_mail" not in general
    assert not general & {"business_credentials", "control_plane"}
    assert "control_plane" in bot_admin
    assert not bot_admin & {"calendar", "gmail", "secretary_calendar", "secretary_mail"}
    assert "code_execution" in pi
    assert not pi & {"discord_admin", "gmail", "calendar", "ops", "production_secrets"}

def test_worker_is_inventory_entry_when_declared() -> None:
    document = _load_inventory()
    profiles = _profile_entries(document)
    if "worker" in profiles:
        worker = _capabilities(document, "worker")
        assert "kanban" in worker or "hermes_kanban" in worker
