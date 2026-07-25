from pathlib import Path
import shutil
import subprocess
import sys

import yaml


ROOT = Path(__file__).parents[1]
VALIDATOR = ROOT / "scripts" / "validate_artifacts.py"


def run_validator(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(VALIDATOR), str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


def clone_design(tmp_path: Path) -> Path:
    clone = tmp_path / "design"
    shutil.copytree(ROOT, clone)
    return clone


def test_validator_rejects_same_specificity_route_collision(tmp_path: Path) -> None:
    """Break caught: two active profiles claim the same Discord route."""
    clone = clone_design(tmp_path)
    profiles_path = clone / "config" / "profiles.yml"
    profiles = yaml.safe_load(profiles_path.read_text(encoding="utf-8"))
    profiles["profiles"]["mail"]["discord_bindings"][0] = {
        "name": "mail-collision",
        "platform": "discord",
        "guild_id": "<discord-guild-id>",
        "chat_id": "<calendar-channel-id>",
        "thread_id": None,
    }
    profiles_path.write_text(
        yaml.safe_dump(profiles, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    result = run_validator(clone)

    assert result.returncode == 1
    assert "route" in result.stdout.lower()
