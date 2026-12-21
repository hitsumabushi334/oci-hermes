"""Governance contracts for the Jev Router layer and the Persona renderer.

Neither is a Hermes Profile/Bot: the Router is an independent routing layer that
dispatches under its own policy caller identity, and the Persona is a model
policy used by a rendering hook.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]
NON_HERMES = {"router", "persona"}


def _load(relative: str) -> dict:
    return yaml.safe_load((ROOT / relative).read_text(encoding="utf-8"))


def test_router_and_persona_are_not_hermes_profiles() -> None:
    """Break caught: the installer creates idle router/persona Bots in Hermes."""
    from runtime.config import list_profile_ids

    for document in ("config/profiles.yml", "policy/profiles.yml"):
        assert not NON_HERMES & set(_load(document)["profiles"]), document
    assert not NON_HERMES & set(_load("config/toolsets.yml")["profile_toolsets"])
    assert not NON_HERMES & set(_load("config/models.yml").get("profile_model_overrides", {}))
    assert not NON_HERMES & set(list_profile_ids())
    assert len(list_profile_ids()) == 14


def test_router_is_a_registered_non_hermes_caller() -> None:
    callers = _load("policy/callers.yml")["callers"]
    router = callers["router"]

    assert router["kind"] == "routing_layer"
    assert router["classification_ceiling"] == "CONFIDENTIAL"
    targets = set(router["allowed_targets"])
    assert {"general", "calendar", "mail", "worker"} <= targets
    assert not targets & {"router", "persona", "discussion_moa", "pi", "ops", "bot_admin"}


def test_router_targets_list_router_as_initiator_in_both_registries() -> None:
    targets = set(_load("policy/callers.yml")["callers"]["router"]["allowed_targets"])
    for document in ("config/profiles.yml", "policy/profiles.yml"):
        profiles = _load(document)["profiles"]
        for profile_id, profile in profiles.items():
            initiators = profile.get("allowed_initiators") or []
            assert ("router" in initiators) == (profile_id in targets), (document, profile_id)


def test_specialist_messenger_accepts_router_caller_from_caller_registry() -> None:
    from runtime.router import RouterError, SpecialistMessenger

    messenger = SpecialistMessenger(caller_profile_id="router")

    messenger.check("calendar", classification="CONFIDENTIAL")
    with pytest.raises(RouterError):
        messenger.check("ops", classification="CONFIDENTIAL")
    with pytest.raises(RouterError):
        messenger.check("pi", classification="CONFIDENTIAL")
    with pytest.raises(RouterError):
        messenger.check("calendar", classification="RESTRICTED")


def test_unregistered_caller_is_still_denied() -> None:
    from runtime.router import RouterError, SpecialistMessenger

    with pytest.raises(RouterError):
        SpecialistMessenger(caller_profile_id="persona").check("calendar", classification="CONFIDENTIAL")


def test_specialist_messenger_attaches_one_existing_local_image(tmp_path) -> None:
    from subprocess import CompletedProcess

    from runtime.router import IMAGE_ONLY_MESSAGE, SpecialistMessenger

    image = tmp_path / "calendar photo.png"
    image.touch()
    directory = tmp_path / "directory.jpg"
    directory.mkdir()
    calls = []

    def run(argv, *, timeout):
        calls.append(argv)
        assert Path(argv[argv.index("--query-file") + 1]).read_text(encoding="utf-8") == IMAGE_ONLY_MESSAGE
        return CompletedProcess(argv, 0, stdout="予定", stderr="")

    messenger = SpecialistMessenger(caller_profile_id="router", runner=run)
    result = messenger.send(target="calendar", message="", image_paths=[tmp_path / "missing.png", image, directory])

    assert result["success"]
    [argv] = calls
    assert argv[1:4] == ["-p", "calendar", "chat"]
    assert argv[argv.index("--image"):] == ["--image", str(image.resolve())]


def test_specialist_messenger_rejects_empty_or_multiple_attachments(tmp_path) -> None:
    from runtime.router import RouterError, SpecialistMessenger

    image, other = tmp_path / "first.png", tmp_path / "second.png"
    image.touch()
    other.touch()
    messenger = SpecialistMessenger(caller_profile_id="router", runner=lambda *args, **kwargs: pytest.fail("unexpected CLI call"))

    with pytest.raises(RouterError, match="non-empty"):
        messenger.send(target="calendar", message="", image_paths=[tmp_path / "missing.png"])
    with pytest.raises(RouterError, match="only one image"):
        messenger.send(target="calendar", message="確認して", image_paths=[image, other])


def test_persona_uses_gemini_flash_through_opencodex_for_confidential_text() -> None:
    models = _load("config/models.yml")
    alias = models["model_aliases"]["opencodex-gemini-flash@1"]

    assert alias["provider_id"] == "opencodex"
    assert alias["upstream_model"] == "gemini-3.8-flash"
    assert "CONFIDENTIAL" in alias["allowed_classifications"]
    assert "RESTRICTED" not in alias["allowed_classifications"]
    assert models["service_models"]["persona"]["default_alias"] == "opencodex-gemini-flash@1"


def test_persona_service_model_resolves_through_the_provider_registry() -> None:
    from runtime.config import resolve_service_model_block

    block = resolve_service_model_block("persona")

    assert block == {
        "default": "gemini-3.8-flash",
        "provider": "opencodex",
        "base_url": "http://127.0.0.1:10100/v1",
        "api_mode": "codex_responses",
    }


def test_briefing_does_not_render_replies_through_persona() -> None:
    toolsets = _load("config/toolsets.yml")

    assert "secretary_persona" not in toolsets["toolset_catalog"]
    assert "secretary_persona" not in toolsets["profile_toolsets"]["briefing"]["allow"]


def test_router_but_not_persona_is_enabled_in_gateway_config() -> None:
    from runtime.config import RuntimeSettings, render_gateway_config

    gateway = render_gateway_config(RuntimeSettings(discord_guild_id="g", general_channel_id="c", calendar_channel_id="k"))

    assert "secretary_router" in gateway["plugins"]["enabled"]
    assert "secretary_persona" not in gateway["plugins"]["enabled"]
    assert _load("config/models.yml")["service_models"]["approval_reviewer"]["default_alias"] == "opencodex-gemini-flash@1"
