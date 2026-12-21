from __future__ import annotations

import json
import os
import sqlite3
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from _support import REPO_ROOT, load_plugin, prepend_path

prepend_path(REPO_ROOT)

from router_layer import RoutingDecision
from runtime.discord_media import (
    ArtifactAuthorizationError,
    native_media_send_env,
    prepare_discord_outbound,
    resolve_authorized_image,
)

# Minimal valid image headers/payloads for magic-byte validation.
PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
GIF_BYTES = b"GIF89a\x01\x00\x01\x00\x00\x00\x00;"
WEBP_BYTES = b"RIFF\x10\x00\x00\x00WEBPVP8 \x04\x00\x00\x00\x00\x00\x00\x00"


def _register_artifact(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    relative_path: str,
    payload: bytes,
    *,
    artifact_id: str | None = None,
    mime_type: str | None = None,
) -> dict:
    target = root / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)

    registry = types.ModuleType("tools.registry")
    registry.tool_result = lambda data=None, **extra: json.dumps(data if data is not None else extra)
    registry.tool_error = lambda message, **extra: json.dumps({"error": str(message), **extra})
    tools = types.ModuleType("tools")
    tools.__path__ = []
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.registry", registry)
    monkeypatch.setenv("ARTIFACT_ROOT", str(root))

    plugin = load_plugin("secretary_artifacts")
    entries: dict[str, dict] = {}
    plugin.register(SimpleNamespace(register_tool=lambda **kw: entries.__setitem__(kw["name"], kw)))

    args: dict[str, object] = {"path": relative_path}
    if artifact_id is not None:
        args["artifact_id"] = artifact_id
    if mime_type is not None:
        args["mime_type"] = mime_type
    result = json.loads(entries["artifact_register"]["handler"](args))
    assert result["success"] is True
    return result


def _decision(target: str) -> RoutingDecision:
    return RoutingDecision(
        target=target,
        probability=0.95,
        probabilities={target: 0.95, "general": 0.05},
        fallback=False,
        reason="confident",
    )


@pytest.mark.parametrize(
    ("filename", "payload", "expected_mime"),
    [
        ("charts/plot.png", PNG_BYTES, "image/png"),
        ("charts/photo.jpg", JPEG_BYTES, "image/jpeg"),
        ("charts/anim.gif", GIF_BYTES, "image/gif"),
        ("charts/banner.webp", WEBP_BYTES, "image/webp"),
    ],
)
def test_resolve_authorized_image_supports_registered_discord_formats(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    filename: str,
    payload: bytes,
    expected_mime: str,
) -> None:
    record = _register_artifact(monkeypatch, tmp_path, filename, payload)

    by_id = resolve_authorized_image(record["artifact_id"])
    by_uri = resolve_authorized_image(record["storage_uri"])

    assert by_id == by_uri
    assert by_id.mime_type == expected_mime
    assert by_id.path == (tmp_path / filename).resolve()
    assert by_id.size_bytes == len(payload)
    assert by_id.format_native_media_directive() == f"MEDIA:{by_id.path}"


def test_resolve_authorized_image_quotes_paths_with_spaces(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = _register_artifact(monkeypatch, tmp_path, "reports/monthly chart.png", PNG_BYTES)

    resolved = resolve_authorized_image(record["artifact_id"])

    assert resolved.format_native_media_directive() == f'MEDIA:"{resolved.path}"'


def test_resolve_authorized_image_rejects_unregistered_and_invalid_references(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "unregistered.png").write_bytes(PNG_BYTES)
    monkeypatch.setenv("ARTIFACT_ROOT", str(tmp_path))

    with pytest.raises(ArtifactAuthorizationError) as exc:
        resolve_authorized_image("artifact_missing")
    assert exc.value.reason == "artifact_not_registered"

    for bad in ("/etc/passwd", "../secret.png", "https://example.com/a.png", "file:///tmp/a.png", ""):
        with pytest.raises(ArtifactAuthorizationError):
            resolve_authorized_image(bad)


def test_resolve_authorized_image_rejects_magic_byte_and_mime_mismatches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = _register_artifact(monkeypatch, tmp_path, "fake.png", b"NOT_A_PNG_SECRET_DATA")
    with pytest.raises(ArtifactAuthorizationError) as exc:
        resolve_authorized_image(fake["artifact_id"])
    assert exc.value.reason == "image_signature_mismatch"

    wrong_mime = _register_artifact(
        monkeypatch, tmp_path, "good.png", PNG_BYTES, mime_type="text/plain"
    )
    with pytest.raises(ArtifactAuthorizationError) as exc2:
        resolve_authorized_image(wrong_mime["artifact_id"])
    assert exc2.value.reason == "mime_type_mismatch"

    txt = _register_artifact(monkeypatch, tmp_path, "note.txt", PNG_BYTES)
    with pytest.raises(ArtifactAuthorizationError) as exc3:
        resolve_authorized_image(txt["artifact_id"])
    assert exc3.value.reason == "unsupported_image_extension"


def test_resolve_authorized_image_rejects_empty_and_oversized_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty = _register_artifact(monkeypatch, tmp_path, "empty.png", b"")
    with pytest.raises(ArtifactAuthorizationError) as exc:
        resolve_authorized_image(empty["artifact_id"])
    assert exc.value.reason == "artifact_empty"

    large = _register_artifact(monkeypatch, tmp_path, "large.png", PNG_BYTES + b"\x00" * 512)
    with pytest.raises(ArtifactAuthorizationError) as exc2:
        resolve_authorized_image(large["artifact_id"], max_bytes=100)
    assert exc2.value.reason == "artifact_too_large"


def test_resolve_authorized_image_rejects_symlinks_and_registry_traversal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "artifacts"
    root.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG_BYTES)

    record = _register_artifact(monkeypatch, root, "chart.png", PNG_BYTES)
    # Swap the registered file with a symlink pointing outside ARTIFACT_ROOT.
    (root / "chart.png").unlink()
    (root / "chart.png").symlink_to(outside)

    with pytest.raises(ArtifactAuthorizationError) as exc:
        resolve_authorized_image(record["artifact_id"])
    assert exc.value.reason == "symlink_not_allowed"

    # Tamper with registry.db to insert a traversal path.
    with sqlite3.connect(root / "registry.db") as conn:
        conn.execute(
            "INSERT INTO artifact_registry (artifact_id, relative_path, mime_type) VALUES (?, ?, ?)",
            ("tampered_id", "../outside.png", "image/png"),
        )
    with pytest.raises(ArtifactAuthorizationError) as exc2:
        resolve_authorized_image("tampered_id")
    assert exc2.value.reason == "path_outside_artifact_root"


def test_legacy_image_resolver_rejects_general_workspace(tmp_path: Path) -> None:
    path = tmp_path / "general" / "artifact_owned" / "chart.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(PNG_BYTES)
    with sqlite3.connect(tmp_path / "registry.db") as conn:
        conn.execute("CREATE TABLE artifact_registry (artifact_id TEXT, relative_path TEXT, mime_type TEXT)")
        conn.execute(
            "INSERT INTO artifact_registry VALUES (?, ?, ?)",
            ("artifact_owned", "general/artifact_owned/chart.png", "image/png"),
        )
    with pytest.raises(ArtifactAuthorizationError) as exc:
        resolve_authorized_image("artifact_owned", artifact_root=tmp_path)
    assert exc.value.reason == "artifact_owner_context_required"


def test_prepare_discord_outbound_strips_raw_media_and_preserves_code_examples(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = _register_artifact(monkeypatch, tmp_path, "plot.png", PNG_BYTES)
    text = (
        "グラフを作成しました。\n"
        f"ARTIFACT_MEDIA:{record['artifact_id']}\n"
        f"MEDIA:artifact-store://{record['artifact_id']}\n"
        "MEDIA:/etc/passwd\n"
        "MEDIA:https://evil.example/image.png\n"
        "[[as_document]]\n"
        "```text\n"
        "MEDIA:/example/in/code.png\n"
        "```\n"
        "> MEDIA:/example/in/quote.png"
    )

    prepared = prepare_discord_outbound(text)

    assert len(prepared.images) == 1  # deduplicated
    assert prepared.images[0].artifact_id == record["artifact_id"]
    assert prepared.stripped_raw_media_count == 2
    assert "/etc/passwd" not in prepared.text
    assert "evil.example" not in prepared.text
    assert "[[as_document]]" not in prepared.text
    assert "MEDIA:/example/in/code.png" in prepared.text
    assert "> MEDIA:/example/in/quote.png" in prepared.text


def test_prepare_discord_outbound_strips_inline_code_raw_media_directives(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ARTIFACT_ROOT", str(tmp_path))
    unregistered = tmp_path / "registry.db"
    unregistered.write_bytes(b"sqlite")

    text = (
        f"Check `MEDIA:{unregistered}` and MEDIA:`{unregistered}`\n"
        "Keep `plain_code` and `MEDIA:` intact."
    )
    prepared = prepare_discord_outbound(text)

    assert prepared.images == ()
    assert prepared.stripped_raw_media_count == 2
    assert str(unregistered) not in prepared.text
    assert "`plain_code`" in prepared.text
    assert "`MEDIA:`" in prepared.text


def test_prepare_discord_outbound_preserves_lowercase_media_prose() -> None:
    text = "Social media: Instagram and TikTok are the top channels."
    prepared = prepare_discord_outbound(text)

    assert prepared.text == text
    assert prepared.images == ()
    assert prepared.stripped_raw_media_count == 0


def test_prepare_discord_outbound_ignores_trailing_punctuation_after_artifact_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = _register_artifact(monkeypatch, tmp_path, "jp.png", PNG_BYTES)
    second = _register_artifact(monkeypatch, tmp_path, "en.png", PNG_BYTES)

    text = f"結果はこちらです: ARTIFACT_MEDIA:{first['artifact_id']}。\nSee MEDIA:artifact-store://{second['artifact_id']}."
    prepared = prepare_discord_outbound(text)

    assert [img.artifact_id for img in prepared.images] == [
        first["artifact_id"],
        second["artifact_id"],
    ]
    assert prepared.rejected == ()
    assert "。" in prepared.text
    assert "." in prepared.text


def test_hermes_send_poster_attaches_authorized_image_with_caption_and_signature(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = _register_artifact(monkeypatch, tmp_path, "chart.png", PNG_BYTES)
    plugin = load_plugin("secretary_router")
    calls: list[list[str]] = []

    def runner(argv):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    poster = plugin.HermesSendPoster(hermes_bin="hermes", runner=runner)
    poster.post(
        platform="discord",
        chat_id="general-1",
        thread_id="thread-42",
        text=f"売上推移です。\nARTIFACT_MEDIA:{record['artifact_id']}",
        profile="Analysis",
    )

    assert len(calls) == 1
    argv = calls[0]
    assert argv[:5] == ["hermes", "send", "--to", "discord:general-1:thread-42", "--"]
    expected_path = (tmp_path / "chart.png").resolve()
    assert argv[5] == f"売上推移です。\n-# generated by Analysis\nMEDIA:{expected_path}"


def test_hermes_send_poster_handles_long_text_multiple_images_and_retry_dedup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = _register_artifact(monkeypatch, tmp_path, "one.png", PNG_BYTES)
    second = _register_artifact(monkeypatch, tmp_path, "two.png", PNG_BYTES)
    plugin = load_plugin("secretary_router")

    attempts: list[str] = []
    failed_once = False

    def runner(argv):
        nonlocal failed_once
        payload = argv[-1]
        attempts.append(payload)
        if str((tmp_path / "two.png").resolve()) in payload and not failed_once:
            failed_once = True
            return SimpleNamespace(returncode=1, stdout="", stderr="transient 429")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    poster = plugin.HermesSendPoster(hermes_bin="hermes", runner=runner)
    long_body = "あ" * plugin.DISCORD_CHUNK_CHARS + "\n最終段落"
    poster.post(
        platform="discord",
        chat_id="general-1",
        thread_id=None,
        text=long_body,
        profile="Analysis",
        image_artifacts=[first["artifact_id"], second["artifact_id"]],
    )

    # Call 1: first text chunk; Call 2: final signed chunk + image 1;
    # Call 3: image 2 fails once; Call 4: ONLY image 2 retried (no duplicate chunk/image 1).
    assert len(attempts) == 4
    assert attempts[0] == "あ" * plugin.DISCORD_CHUNK_CHARS
    assert attempts[1] == f"最終段落\n-# generated by Analysis\nMEDIA:{(tmp_path / 'one.png').resolve()}"
    assert attempts[2] == f"MEDIA:{(tmp_path / 'two.png').resolve()}"
    assert attempts[3] == f"MEDIA:{(tmp_path / 'two.png').resolve()}"


def test_run_job_supports_attachment_only_and_drops_unauthorized_only_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = _register_artifact(monkeypatch, tmp_path, "only.png", PNG_BYTES)
    plugin = load_plugin("secretary_router")
    calls: list[list[str]] = []
    poster = plugin.HermesSendPoster(
        hermes_bin="hermes",
        runner=lambda argv: calls.append(argv) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )

    slot = plugin.TurnEntry("assistant", "analysis", None, max_chars=2000)
    job = plugin.RouteJob(
        target="analysis",
        message="グラフを出して",
        platform="discord",
        chat_id="general-1",
        thread_id="thread-9",
        decision=_decision("analysis"),
        reply_slot=slot,
    )
    plugin.run_job(
        job,
        messenger=SimpleNamespace(
            send=lambda **kw: {
                "success": True,
                "status": "completed",
                "output": "",
                "image_artifacts": [record["artifact_id"]],
            }
        ),
        poster=poster,
    )

    assert len(calls) == 1
    assert calls[0][-1] == f"-# generated by Analysis\nMEDIA:{(tmp_path / 'only.png').resolve()}"
    assert slot.text == "[画像添付]"

    # Output containing only an unauthorized raw MEDIA: path must not invoke hermes send.
    calls.clear()
    plugin.run_job(
        job,
        messenger=SimpleNamespace(
            send=lambda **kw: {"success": True, "status": "completed", "output": "MEDIA:/etc/passwd"}
        ),
        poster=poster,
    )
    assert calls == []


def test_gateway_transform_llm_output_authorizes_artifacts_and_strips_raw_media(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = _register_artifact(monkeypatch, tmp_path, "direct.png", PNG_BYTES)
    plugin = load_plugin("secretary_router")
    hooks: dict[str, list] = {}
    plugin.register(SimpleNamespace(register_hook=lambda name, cb, **options: hooks.setdefault(name, []).append(cb)))
    [transform] = hooks["transform_llm_output"]

    # Non-gateway turns are untouched.
    assert (
        transform(
            response_text=f"ARTIFACT_MEDIA:{record['artifact_id']}",
            session_id="s1",
            model="m1",
            platform="cli",
        )
        is None
    )

    # Ordinary gateway text without directives returns None (no-op).
    assert (
        transform(
            response_text="通常の返信です。",
            session_id="s1",
            model="m1",
            platform="gateway",
        )
        is None
    )

    # Gateway reply rewrites authorized artifact and strips raw MEDIA:.
    rewritten = transform(
        response_text=f"結果です。\nARTIFACT_MEDIA:{record['artifact_id']}\nMEDIA:/etc/shadow",
        session_id="s1",
        model="m1",
        platform="gateway",
    )
    assert rewritten == f"結果です。\nMEDIA:{(tmp_path / 'direct.png').resolve()}"

    # Attachment-only reply whose directive is rejected must return [SILENT]
    # (never empty string, which Hermes ignores and falls back to raw text).
    suppressed = transform(
        response_text="ARTIFACT_MEDIA:missing_artifact",
        session_id="s1",
        model="m1",
        platform="gateway",
    )
    assert suppressed == "[SILENT]"


def test_native_media_send_env_enables_strict_mode_and_allows_artifact_root(
    tmp_path: Path,
) -> None:
    env = native_media_send_env(
        {"ARTIFACT_ROOT": str(tmp_path), "HERMES_MEDIA_ALLOW_DIRS": "/existing/dir"},
    )
    assert env["HERMES_MEDIA_DELIVERY_STRICT"] == "1"
    allow_dirs = env["HERMES_MEDIA_ALLOW_DIRS"].split(os.pathsep)
    assert "/existing/dir" in allow_dirs
    assert str(tmp_path.resolve()) in allow_dirs


def test_hermes_send_poster_default_runner_passes_strict_media_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ARTIFACT_ROOT", str(tmp_path))
    plugin = load_plugin("secretary_router")
    captured: dict[str, object] = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        captured["env"] = kwargs["env"]
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(plugin.subprocess, "run", fake_run)
    plugin.HermesSendPoster._run(["hermes", "send", "--to", "discord:1", "--", "hello"])

    assert captured["argv"] == ["hermes", "send", "--to", "discord:1", "--", "hello"]
    env = captured["env"]
    assert isinstance(env, dict)
    assert env["HERMES_MEDIA_DELIVERY_STRICT"] == "1"
    assert str(tmp_path.resolve()) in env["HERMES_MEDIA_ALLOW_DIRS"].split(os.pathsep)


def test_gateway_env_example_configures_strict_native_media_delivery() -> None:
    text = (REPO_ROOT / "deployment" / "oci" / "gateway.env.example").read_text(encoding="utf-8")
    assert "HERMES_MEDIA_DELIVERY_STRICT=1" in text
    assert "HERMES_MEDIA_ALLOW_DIRS=/var/lib/hermes-secretary/artifacts" in text


def test_rendered_gateway_and_profile_configs_allow_artifact_root_for_direct_replies(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from runtime import config as runtime_config

    artifact_dir = str(tmp_path / "artifacts")
    monkeypatch.setenv("ARTIFACT_ROOT", artifact_dir)
    settings = runtime_config.RuntimeSettings(
        discord_guild_id="100",
        general_channel_id="200",
        calendar_channel_id="300",
    )

    gateway_cfg = runtime_config.render_gateway_config(settings)
    assert gateway_cfg["gateway"]["strict"] is True
    assert gateway_cfg["gateway"]["media_delivery_allow_dirs"] == [artifact_dir]

    profile_cfgs = runtime_config.render_profile_configs(settings)
    assert profile_cfgs
    for profile_id, cfg in profile_cfgs.items():
        assert cfg["gateway"]["strict"] is True, profile_id
        assert cfg["gateway"]["media_delivery_allow_dirs"] == [artifact_dir], profile_id
