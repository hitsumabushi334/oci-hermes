from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest
from _support import load_plugin
from test_discord_image_posting import PNG_BYTES, _decision, _register_artifact

from runtime import discord_media
from runtime.discord_media import (
    ALLOWED_ATTACHMENT_MIME_TYPES,
    ArtifactAuthorizationError,
    prepare_discord_outbound,
    resolve_authorized_artifact,
)

OWNER = {"caller_profile": "general", "caller_user_id": "user", "caller_session_id": "session"}


def _owned(monkeypatch, root, filename, payload):
    record = _register_artifact(monkeypatch, root, filename, payload)
    destination = root / "general" / record["artifact_id"] / filename
    destination.parent.mkdir(parents=True)
    (root / filename).rename(destination)
    with sqlite3.connect(root / "registry.db") as db:
        db.execute(
            "UPDATE artifact_registry SET relative_path=?, owner_profile=?, owner_user_id=?, owner_session_id=? "
            "WHERE artifact_id=?",
            (destination.relative_to(root).as_posix(), "general", "user", "session", record["artifact_id"]),
        )
    return record["artifact_id"], destination


@pytest.mark.parametrize(
    ("filename", "payload"),
    [("調査結果.md", b"# Sources"), ("notes.txt", b"plain"), ("data.csv", b"y,value\nA,-1"),
     ("result.json", b'{"answer": 1}'), ("figure.png", PNG_BYTES)],
)
def test_general_gateway_delivery(monkeypatch, tmp_path, filename, payload):
    artifact_id, path = _owned(monkeypatch, tmp_path, filename, payload)
    assert resolve_authorized_artifact(artifact_id, **OWNER).mime_type == ALLOWED_ATTACHMENT_MIME_TYPES[path.suffix]
    context = ModuleType("gateway.session_context")
    monkeypatch.setattr(context, "bound_session_env", {
        "HERMES_SESSION_PLATFORM": "discord",
        "HERMES_SESSION_PROFILE": "general",
        "HERMES_SESSION_ACTOR_ID": "user",
    }.get, raising=False)
    monkeypatch.setitem(sys.modules, "gateway.session_context", context)
    plugin = load_plugin("secretary_router")
    message = f"MEDIA:artifact-store://{artifact_id}\nMEDIA:/etc/passwd"
    hooks = {}
    plugin.register(SimpleNamespace(register_hook=lambda name, cb, **options: hooks.update({name: (cb, options)})))
    transform, options = hooks["transform_llm_output"]
    assert options == {"hold_stream": True}
    assert transform(response_text=message, platform="discord", session_id="session") == f"MEDIA:{path}"
    assert transform(response_text="ordinary reply", platform="discord", session_id="session") is None
    assert "配信できませんでした" in plugin._transform_llm_output(
        response_text=message, platform="gateway", session_id="different",
    )


def test_root_general_gateway_delivers_with_bound_session(monkeypatch, tmp_path):
    artifact_id, path = _owned(monkeypatch, tmp_path, "note.txt", b"example")
    context = ModuleType("gateway.session_context")
    bound = {
        "HERMES_SESSION_PLATFORM": "discord",
        "HERMES_SESSION_PROFILE": "default",
        "HERMES_SESSION_ACTOR_ID": "user",
        "HERMES_SESSION_ID": "session",
    }
    monkeypatch.setattr(context, "bound_session_env", lambda name: bound.get(name, ""), raising=False)
    monkeypatch.setitem(sys.modules, "gateway.session_context", context)
    constants = ModuleType("hermes_constants")
    monkeypatch.setattr(constants, "get_hermes_home", lambda: "/runtime", raising=False)
    monkeypatch.setattr(constants, "profile_name_for_home", lambda _: "default", raising=False)
    monkeypatch.setitem(sys.modules, "hermes_constants", constants)
    plugin = load_plugin("secretary_router")
    message = f"ARTIFACT_MEDIA:{artifact_id}"
    assert plugin._transform_llm_output(response_text=message, platform="gateway", session_id="session") == (
        f"MEDIA:{path}"
    )
    assert plugin._transform_llm_output(
        response_text=message, platform="gateway", session_id="different",
    ) == "[SILENT]"


def test_csv_credential_column_is_rejected_on_delivery(monkeypatch, tmp_path):
    artifact_id, _ = _owned(monkeypatch, tmp_path, "table.csv", b"AWS_SECRET_ACCESS_KEY\n" + b"a" * 40)
    assert not prepare_discord_outbound(f"ARTIFACT_MEDIA:{artifact_id}", **OWNER).has_deliverable


def test_windows_attachment_compares_birth_times_and_file_ids(monkeypatch, tmp_path):
    path = tmp_path / "note.txt"
    path.write_bytes(b"example")
    info = path.stat()

    def file_info(ctime, inode):
        return SimpleNamespace(
            st_mode=info.st_mode, st_nlink=info.st_nlink, st_size=info.st_size,
            st_mtime_ns=info.st_mtime_ns, st_dev=info.st_dev, st_ino=inode,
            st_ctime_ns=ctime, st_birthtime_ns=100,
        )

    path_type = type(path)
    monkeypatch.setattr(discord_media, "os", SimpleNamespace(name="nt", fstat=lambda _: file_info(200, 1)))
    monkeypatch.setattr(path_type, "resolve", lambda self, **_: self)
    monkeypatch.setattr(path_type, "is_symlink", lambda _: False)
    monkeypatch.setattr(path_type, "lstat", lambda _: file_info(100, 1))
    assert discord_media._read_attachment(path, tmp_path, 10) == b"example"
    monkeypatch.setattr(path_type, "lstat", lambda _: file_info(100, 2))
    with pytest.raises(ArtifactAuthorizationError, match="artifact_integrity_mismatch"):
        discord_media._read_attachment(path, tmp_path, 10)


@pytest.mark.parametrize(
    "identities",
    [{}, {"caller_profile": "analysis"}, {**OWNER, "caller_user_id": "other"},
     {**OWNER, "caller_user_id": ""}, {**OWNER, "caller_session_id": "other"},
     {**OWNER, "caller_session_id": None}],
)
def test_general_owner_mismatch(monkeypatch, tmp_path, identities):
    artifact_id, _ = _owned(monkeypatch, tmp_path, "a.md", b"body")
    with pytest.raises(ArtifactAuthorizationError, match="artifact_owner_mismatch"):
        resolve_authorized_artifact(artifact_id, **identities)


@pytest.mark.parametrize("owner_profile", [None, "analysis"])
def test_general_cannot_read_legacy_or_specialist(monkeypatch, tmp_path, owner_profile):
    record = _register_artifact(monkeypatch, tmp_path, "a.md", b"body")
    with sqlite3.connect(tmp_path / "registry.db") as db:
        db.execute("UPDATE artifact_registry SET owner_profile=?", (owner_profile,))
    assert resolve_authorized_artifact(record["artifact_id"]).mime_type == "text/markdown"
    with pytest.raises(ArtifactAuthorizationError, match="artifact_owner_mismatch"):
        resolve_authorized_artifact(record["artifact_id"], **OWNER)


@pytest.mark.parametrize(
    ("filename", "payload", "mime_type", "reason"),
    [
        ("wrong.md", b"body", "text/plain", "mime_type_mismatch"),
        ("wrong.png", b"plain", "image/png", "image_signature_mismatch"),
        ("wrong.csv", b'"unclosed', "text/csv", "artifact_document_invalid"),
        ("wrong.json", b"{", "application/json", "artifact_document_invalid"),
        ("embedded-nul.txt", b"\0", "text/plain", "artifact_document_invalid"),
        ("bad.txt", b"\xff", "text/plain", "artifact_document_invalid"),
        ("secret.md", b"AWS_SECRET_ACCESS_KEY=example-value", "text/markdown", "artifact_document_invalid"),
        ("classified.txt", b"RESTRICTED", "text/plain", "artifact_document_invalid"),
        (".hidden.txt", b"body", "text/plain", "unsafe_artifact_filename"),
        ("credentials.txt", b"body", "text/plain", "unsafe_artifact_filename"),
    ],
)
def test_rejects_unsafe_legacy_document(monkeypatch, tmp_path, filename, payload, mime_type, reason):
    record = _register_artifact(monkeypatch, tmp_path, filename, payload, mime_type=mime_type)
    with pytest.raises(ArtifactAuthorizationError, match=reason):
        resolve_authorized_artifact(record["artifact_id"])


@pytest.mark.parametrize(
    ("change", "reason"),
    [("content", "artifact_integrity_mismatch"), ("symlink", "symlink_not_allowed"),
     ("hardlink", "artifact_not_single_regular_file")],
)
def test_registered_file_cannot_be_swapped(monkeypatch, tmp_path, change, reason):
    artifact_id, path = _owned(monkeypatch, tmp_path, "file.txt", b"abcd")
    other = tmp_path / "other.txt"
    other.write_bytes(b"abcd")
    if change == "content":
        path.write_bytes(b"ABCD")
    else:
        path.unlink()
        if change == "symlink":
            path.symlink_to(other)
        else:
            path.hardlink_to(other)
    with pytest.raises(ArtifactAuthorizationError, match=reason):
        resolve_authorized_artifact(artifact_id, **OWNER)


def test_batch_limits_and_image_compatibility(monkeypatch, tmp_path):
    def register(index, name, payload):
        return _register_artifact(monkeypatch, tmp_path, f"{index}-{name}", payload)["artifact_id"]

    image = register(0, "chart.png", PNG_BYTES)
    documents = [register(i, "empty.txt", b"") for i in range(1, 5)]
    prepared = prepare_discord_outbound("", extra_artifacts=[image, *documents])
    assert [item.artifact_id for item in prepared.attachments] == [image, *documents[:3]]
    assert prepared.images == prepared.attachments[:1]
    assert [item.reason for item in prepared.rejected] == ["image_limit_exceeded"]
    assert not prepare_discord_outbound("", extra_artifacts=documents, allow_documents=False).has_deliverable

    maximum = 10 * 1024 * 1024
    image_payload = PNG_BYTES.ljust(maximum, b"\0")
    large = [register(i, "chart.png", image_payload) for i in (5, 6)]
    oversized = register(7, "chart.png", image_payload + b"\0")
    prepared = prepare_discord_outbound("", extra_artifacts=[*large, image, oversized])
    assert len(prepared.attachments) == 2
    assert [item.reason for item in prepared.rejected] == ["attachment_total_size_exceeded", "artifact_too_large"]


def test_router_mixed_delivery_formats_caption_and_retries_only_unsent_file(monkeypatch, tmp_path):
    document, document_path = _owned(monkeypatch, tmp_path, "概要.md", b"# Report")
    image, image_path = _owned(monkeypatch, tmp_path, "plot.png", PNG_BYTES)
    plugin = load_plugin("secretary_router")
    monkeypatch.setattr(plugin, "render_or_original", lambda text: text.replace("原文", "整形済"))
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        if len(calls) == 3:
            return subprocess.CompletedProcess(argv, 1, '{"error":"not sent","retryable":true}', "")
        return subprocess.CompletedProcess(argv, 0, '{"success":true,"message_id":"1"}', "")

    monkeypatch.setattr(plugin.subprocess, "run", runner)
    job = plugin.RouteJob(
        target="general", message="attach", platform="discord", chat_id="100", thread_id="200",
        decision=_decision("general"), caller_user_id="user", caller_session_id="session",
    )
    response = {
        "success": True, "status": "completed", "output": "あ" * plugin.DISCORD_CHUNK_CHARS + "\n原文",
        "artifacts": [{"artifact_id": document}, {"artifact_id": image}],
        "destination": "discord:999", "webhook": "https://example.invalid",
    }
    plugin.run_job(job, messenger=SimpleNamespace(send=lambda **_: response), poster=plugin.HermesSendPoster())
    assert all(argv[2:6] == ["--json", "--to", "discord:100:200", "--"] for argv in calls)
    assert [argv[-1] for argv in calls] == [
        "あ" * plugin.DISCORD_CHUNK_CHARS,
        f"整形済\n-# generated by General\nMEDIA:{document_path}",
        f"MEDIA:{image_path}", f"MEDIA:{image_path}",
    ]


@pytest.mark.parametrize(
    "receipt",
    [{"success": True, "message_id": "123", "warnings": ["Failed to send media"]},
     {"success": False, "partial_success": True, "message_id": "123", "retryable": True},
     {"skipped": True}, {"success": True, "message_id": "123", "delivery_unconfirmed": "unknown"}],
)
def test_failed_or_uncertain_attachment_is_not_retried_or_reported_as_success(monkeypatch, tmp_path, receipt):
    artifact_id, _ = _owned(monkeypatch, tmp_path, "result.json", b"{}")
    plugin = load_plugin("secretary_router")
    calls = []

    def runner(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps(receipt), "")

    poster = plugin.HermesSendPoster(runner=runner)
    with pytest.raises(plugin.AttachmentSendError):
        poster.post(platform="discord", chat_id="100", thread_id=None, text="", image_artifacts=[artifact_id], **OWNER)
    assert len(calls) == 1
    assert calls[0][-1].startswith("MEDIA:")


@pytest.mark.parametrize(("platform", "chat_id"), [("discord", "100:200"), ("discord", "https://example.invalid"),
                                                  ("webhook", "100")])
def test_rejects_untrusted_destination(monkeypatch, tmp_path, platform, chat_id):
    artifact_id, _ = _owned(monkeypatch, tmp_path, "notes.txt", b"text")
    plugin = load_plugin("secretary_router")
    poster = plugin.HermesSendPoster(runner=lambda _: pytest.fail("must not send"))
    with pytest.raises(plugin.HermesSendError, match="invalid"):
        poster.post(platform=platform, chat_id=chat_id, thread_id=None, text=f"ARTIFACT_MEDIA:{artifact_id}", **OWNER)
