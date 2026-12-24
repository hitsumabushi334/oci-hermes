from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest
import yaml

from runtime.config import (
    RuntimeSettings,
    list_profile_ids,
    resolve_model_block,
    write_configs,
)

ROOT = Path(__file__).resolve().parents[1]
SMOKE = ROOT / "deployment" / "oci" / "smoke-test.sh"


def test_smoke_test_uses_registry_and_independent_provider_health() -> None:
    text = SMOKE.read_text(encoding="utf-8")
    assert "expected_model_provider" not in text
    assert "empty/cursor" not in text
    assert "for profile_name in general calendar researcher" not in text
    assert "list_profile_ids" in text
    assert "resolve_model_block" in text
    assert 'for field in ("provider", "default", "base_url", "api_mode")' in text
    assert "uses_opencodex" in text
    assert "opencode_go_routes" in text
    assert 'env -u OPENCODE_GO_API_KEY' in text
    assert 'HERMES_HOME="${HERMES_HOME}/profiles/${profile}"' in text
    assert '--provider "${provider}" -m "${model}"' in text
    assert "uses_cursor" in text
    assert "uses_claude_directsdk" in text
    assert "opencodex readiness failed; profiles using opencodex are not ready" in text
    assert "cursor /health failed; profiles using cursor are not ready" in text
    assert "cursor direct runtime is required for OCI minimal smoke" not in text
    assert "Cursor Direct health skipped (no generated profile uses cursor)" in text
    assert "secretary_(calendar|bridge|time)" in text or "secretary_bridge" in text
    assert "invoke_profile" not in text


def test_standard_deploy_registry_emits_api_mode_for_all_profiles(tmp_path: Path) -> None:
    settings = RuntimeSettings(
        discord_guild_id="guild",
        general_channel_id="general",
        calendar_channel_id="calendar",
    )
    write_configs(tmp_path, settings)

    profile_ids = list_profile_ids()
    assert len(profile_ids) == 14
    for profile_id in profile_ids:
        expected = resolve_model_block(profile_id)
        if profile_id == "general":
            assert expected["provider"] == "claude-subscription-directsdk-experimental"
            assert expected["api_mode"] == "chat_completions"
        else:
            assert expected["provider"] == "opencodex"
            assert expected["api_mode"] == "codex_responses"
        parsed = cast(
            dict[str, object],
            yaml.safe_load(
                (tmp_path / "profiles" / profile_id / "config.yaml").read_text(encoding="utf-8")
            ),
        )
        assert parsed["model"] == expected

    registry_script = SMOKE.read_text(encoding="utf-8").split("<<'PY'\n", 1)[1].split("\nPY", 1)[0]
    registry_probe = subprocess.run(
        [sys.executable, "-c", registry_script, str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        check=True,
        text=True,
    )
    assert json.loads(registry_probe.stdout)["opencode_go_routes"] == {
        profile_id: {"provider": "opencodex", "model": "opencode-go/deepseek-v4.1-flash"}
        for profile_id in ("researcher", "calendar")
    }


@pytest.mark.parametrize("key", ["go-test-key", ""])
def test_opencodex_profiles_do_not_receive_native_opencode_go_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", key)
    settings = RuntimeSettings(
        discord_guild_id="guild",
        general_channel_id="general",
        calendar_channel_id="calendar",
    )
    write_configs(tmp_path, settings)

    for home in [tmp_path, *(tmp_path / "profiles").iterdir()]:
        env_path = home / ".env"
        config = (home / "config.yaml").read_text(encoding="utf-8")
        assert "OPENCODE_GO_API_KEY" not in config
        env = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
        assert "OPENCODE_GO_API_KEY=" not in env


@pytest.mark.parametrize(
    ("local_assignment", "expected_assignment"),
    [
        ("OPENCODE_GO_API_KEY=rotated-test-key\n", "OPENCODE_GO_API_KEY=rotated-test-key\n"),
        ('export OPENCODE_GO_API_KEY="rotated-test-key"\n', 'export OPENCODE_GO_API_KEY="rotated-test-key"\n'),
        ("OPENCODE_GO_API_KEY=   \n", "OPENCODE_GO_API_KEY=gateway-test-key\n"),
        ('OPENCODE_GO_API_KEY="" # not set\n', "OPENCODE_GO_API_KEY=gateway-test-key\n"),
    ],
)
def test_config_regeneration_preserves_a_nonblank_profile_opencode_go_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, local_assignment: str, expected_assignment: str
) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "gateway-test-key")
    settings = RuntimeSettings(
        discord_guild_id="guild",
        general_channel_id="general",
        calendar_channel_id="calendar",
        model_provider="opencode-go",
        model="deepseek-v4.1-flash",
    )
    write_configs(tmp_path, settings)
    env_path = tmp_path / "profiles" / "researcher" / ".env"
    env_path.write_text(f"UNRELATED_KEY=present\n{local_assignment}", encoding="utf-8")

    write_configs(tmp_path, settings)

    assert env_path.read_text(encoding="utf-8") == f"UNRELATED_KEY=present\n{expected_assignment}"


def test_provider_health_gates_only_used_profiles() -> None:
    expected = {
        "general": "opencodex",
        "calendar": "opencodex",
        "discussion": "opencodex",
    }
    used = {"opencodex"}
    opencodex_ready = False
    cursor_ready = False
    provider_status = {
        "opencodex": "ready" if opencodex_ready else "not_ready",
        "cursor": "ready" if cursor_ready else "not_ready",
    }
    failures: list[str] = []
    profile_ready = {}
    for profile_id, provider in expected.items():
        ready = provider_status.get(provider) == "ready"
        profile_ready[profile_id] = ready
        if not ready:
            failures.append(f"{profile_id} provider={provider}")
    if "opencodex" in used and not opencodex_ready:
        failures.append("opencodex readiness failed; profiles using opencodex are not ready")
    if "cursor" in used and not cursor_ready:
        failures.append("cursor /health failed; profiles using cursor are not ready")

    assert profile_ready == {
        "general": False,
        "calendar": False,
        "discussion": False,
    }
    assert any("opencodex readiness failed" in item for item in failures)
    assert not any("cursor /health failed" in item for item in failures)
