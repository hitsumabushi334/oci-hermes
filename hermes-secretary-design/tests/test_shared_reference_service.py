from __future__ import annotations

import importlib.util
import json
from pathlib import Path

REPO_ROOT = Path(__file__).parents[2]


def _load_plugin(monkeypatch):
    import sys
    import types

    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **kwargs: json.dumps(data or kwargs)
    registry.tool_error = lambda message, **kwargs: json.dumps({"error": message, **kwargs})
    tools = types.ModuleType("tools")
    tools.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)
    spec = importlib.util.spec_from_file_location(
        "secretary_shared_reference_test_plugin",
        REPO_ROOT / "hermes-secretary-design/plugins/secretary_shared_reference/__init__.py",
    )
    assert spec and spec.loader
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    return plugin


def _mail_payload(**overrides):
    payload = {
        "reference_id": "ref_mail_1",
        "owner_user_id": "user-1",
        "resource_type": "GMAIL_DRAFT",
        "source_profile_id": "mail",
        "external_system": "GMAIL",
        "external_resource_id": "draft-1",
        "display_label": "Release notes",
    }
    payload.update(overrides)
    return payload


def test_shared_reference_acl_and_typed_lifecycle(monkeypatch, tmp_path) -> None:
    plugin = _load_plugin(monkeypatch)
    service = plugin.SharedReferenceService(tmp_path / "shared.db")

    created = service.create(_mail_payload(), caller_profile="mail")
    assert created["status"] == "completed"
    assert created["reference"]["resource_type"] == "GMAIL_DRAFT"

    resolved = service.resolve(
        owner_user_id="user-1",
        expression="release notes",
        resource_types=["GMAIL_DRAFT"],
        caller_profile="general",
    )
    assert resolved["status"] == "resolved"
    assert resolved["selected_reference_id"] == "ref_mail_1"

    cross_user_resolve = service.resolve(
        owner_user_id="user-2",
        expression="release notes",
        resource_types=["GMAIL_DRAFT"],
        caller_profile="general",
    )
    assert cross_user_resolve["status"] == "not_found"
    assert service.list_recent(owner_user_id="user-2", caller_profile="general")["items"] == []

    denied = service.revoke(
        "ref_mail_1", owner_user_id="user-2", caller_profile="mail"
    )
    assert denied["status"] == "denied"
    revoked = service.revoke(
        "ref_mail_1", owner_user_id="user-1", caller_profile="mail"
    )
    assert revoked["status"] == "completed"
    assert service.list_recent(owner_user_id="user-1", caller_profile="general")["items"] == []


def test_shared_reference_rejects_source_profile_spoofing(monkeypatch, tmp_path) -> None:
    plugin = _load_plugin(monkeypatch)
    service = plugin.SharedReferenceService(tmp_path / "shared.db")

    denied = service.create(
        _mail_payload(source_profile_id="calendar"),
        caller_profile="mail",
    )

    assert denied["status"] == "denied"
    assert "source_profile_id" in denied["error"]


def test_shared_reference_rejects_secret_metadata_keys(monkeypatch, tmp_path) -> None:
    plugin = _load_plugin(monkeypatch)
    service = plugin.SharedReferenceService(tmp_path / "shared.db")

    denied = service.create(
        _mail_payload(metadata={"body": "secret"}),
        caller_profile="mail",
    )

    assert denied["status"] == "denied"
    assert "metadata" in denied["error"]


def test_shared_reference_accepts_bounded_metadata_detail(monkeypatch, tmp_path) -> None:
    plugin = _load_plugin(monkeypatch)
    service = plugin.SharedReferenceService(tmp_path / "shared.db")

    created = service.create(
        _mail_payload(
            reference_id="ref_mail_metadata",
            detail={
                "tags": ["release", "mail"],
                "labels": ["customer-visible"],
                "confidence": 0.75,
                "status": "ACTIVE",
                "source_url": "https://example.test/releases/1",
                "mime_type": "text/plain",
                "size_bytes": 128,
                "checksum": "a" * 64,
                "classification": "INTERNAL",
            },
            metadata={"tags": ["bounded"]},
        ),
        caller_profile="mail",
    )

    assert created["status"] == "completed"
    assert created["reference"]["detail"]["confidence"] == 0.75
    assert created["reference"]["metadata"]["tags"] == ["bounded"]


def test_shared_reference_rejects_invalid_metadata_detail_values(
    monkeypatch, tmp_path
) -> None:
    plugin = _load_plugin(monkeypatch)
    service = plugin.SharedReferenceService(tmp_path / "shared.db")

    for field, value in (
        ("notes", "body text"),
        ("summary", "body text"),
        ("url", "https://example.test"),
        ("confidence", 1.1),
        ("source_url", "javascript:alert(1)"),
        ("size_bytes", -1),
        ("checksum", "not-hex"),
    ):
        denied = service.create(
            _mail_payload(
                reference_id=f"ref_invalid_{field}",
                metadata={field: value},
            ),
            caller_profile="mail",
        )
        assert denied["status"] == "denied"
        assert "metadata" in denied["error"]


def test_shared_reference_rejects_body_like_display_labels(
    monkeypatch, tmp_path
) -> None:
    plugin = _load_plugin(monkeypatch)
    service = plugin.SharedReferenceService(tmp_path / "shared.db")

    for reference_id, label in (
        ("ref_label_long", "x" * 201),
        ("ref_label_newline", "Release notes\nfull body"),
        ("ref_label_token", "x" * 80),
    ):
        denied = service.create(
            _mail_payload(reference_id=reference_id, display_label=label),
            caller_profile="mail",
        )
        assert denied["status"] == "denied"
        assert "display_label" in denied["error"]


def test_shared_reference_caps_serialized_metadata_detail(
    monkeypatch, tmp_path
) -> None:
    plugin = _load_plugin(monkeypatch)
    service = plugin.SharedReferenceService(tmp_path / "shared.db")

    denied = service.create(
        _mail_payload(
            metadata={"tags": ["x" * 80] * 101},
        ),
        caller_profile="mail",
    )

    assert denied["status"] == "denied"
    assert "8 KiB" in denied["error"]


def test_shared_reference_analysis_can_read_artifact_references(
    monkeypatch, tmp_path
) -> None:
    plugin = _load_plugin(monkeypatch)
    service = plugin.SharedReferenceService(tmp_path / "shared.db")

    created = service.create(
        {
            "reference_id": "ref_artifact_1",
            "owner_user_id": "user-1",
            "resource_type": "ARTIFACT",
            "source_profile_id": "analysis",
            "external_system": "ARTIFACT_STORE",
            "external_resource_id": "artifact-1",
            "display_label": "analysis artifact",
        },
        caller_profile="analysis",
    )
    assert created["status"] == "completed"

    resolved = service.resolve(
        owner_user_id="user-1",
        expression="analysis artifact",
        resource_types=["ARTIFACT"],
        caller_profile="analysis",
    )

    assert resolved["status"] == "resolved"
    assert resolved["selected_reference_id"] == "ref_artifact_1"


def test_shared_reference_handler_derives_owner_from_session(
    monkeypatch, tmp_path
) -> None:
    plugin = _load_plugin(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.setenv(
        "SHARED_REFERENCE_DB", "${HERMES_HOME}/data/shared/references.db"
    )
    plugin.set_caller_resolver(lambda _kwargs: "mail")

    result = plugin._handle(
        "shared_reference_create",
        _mail_payload(owner_user_id="model-supplied-user"),
        session_id="session-1",
        task_id="task-1",
    )

    import json

    parsed = json.loads(result)
    assert parsed["status"] == "completed"
    assert (tmp_path / "hermes" / "data" / "shared" / "references.db").is_file()
    assert parsed["reference"]["owner_user_id"] == "hermes-session:session-1"


def test_shared_reference_handler_scopes_reads_and_revoke_to_owner(
    monkeypatch, tmp_path
) -> None:
    plugin = _load_plugin(monkeypatch)
    monkeypatch.setenv("SHARED_REFERENCE_DB", str(tmp_path / "shared.db"))
    plugin.set_caller_resolver(lambda _kwargs: "mail")

    created = json.loads(
        plugin._handle(
            "shared_reference_create",
            _mail_payload(owner_user_id="model-supplied-user"),
            session_id="session-1",
        )
    )
    assert created["status"] == "completed"
    reference_id = created["reference_id"]

    cross_user_resolve = json.loads(
        plugin._handle(
            "shared_reference_resolve",
            {"owner_user_id": "hermes-session:session-1", "expression": "Release"},
            session_id="session-2",
        )
    )
    assert cross_user_resolve["status"] == "not_found"
    cross_user_list = json.loads(
        plugin._handle(
            "shared_reference_list_recent",
            {"owner_user_id": "hermes-session:session-1"},
            session_id="session-2",
        )
    )
    assert cross_user_list["items"] == []
    cross_user_revoke = json.loads(
        plugin._handle(
            "shared_reference_revoke",
            {"reference_id": reference_id},
            session_id="session-2",
        )
    )
    assert cross_user_revoke["status"] == "denied"


def test_shared_reference_canonical_owner_allows_cross_profile_resolve(
    monkeypatch, tmp_path
) -> None:
    """With SHARED_REFERENCE_OWNER_ID, different profiles share one owner namespace."""
    plugin = _load_plugin(monkeypatch)
    monkeypatch.setenv("SHARED_REFERENCE_DB", str(tmp_path / "shared.db"))
    monkeypatch.setenv("SHARED_REFERENCE_OWNER_ID", "operator-user-1")
    plugin.set_caller_resolver(lambda _kwargs: "mail")

    created = json.loads(
        plugin._handle(
            "shared_reference_create",
            _mail_payload(owner_user_id="model-supplied-user"),
            session_id="session-1",
        )
    )
    assert created["status"] == "completed"
    assert created["reference"]["owner_user_id"] == "operator-user-1"
    reference_id = created["reference_id"]

    # A different Hermes session/profile resolves the same reference because the
    # operator-owned canonical identity is stable across sessions.
    plugin.set_caller_resolver(lambda _kwargs: "general")
    resolved = json.loads(
        plugin._handle(
            "shared_reference_resolve",
            {"expression": "Release"},
            session_id="session-2",
        )
    )
    assert resolved["status"] == "resolved"
    assert resolved["selected_reference_id"] == reference_id

    listed = json.loads(
        plugin._handle(
            "shared_reference_list_recent",
            {},
            session_id="session-2",
        )
    )
    assert len(listed["items"]) == 1
    assert listed["items"][0]["reference_id"] == reference_id

    # Cross-profile reads/list work; revoke stays limited to the source profile
    # (or bot_admin) even when the owner identity is shared.
    plugin.set_caller_resolver(lambda _kwargs: "mail")
    revoked = json.loads(
        plugin._handle(
            "shared_reference_revoke",
            {"reference_id": reference_id},
            session_id="session-2",
        )
    )
    assert revoked["status"] == "completed"
