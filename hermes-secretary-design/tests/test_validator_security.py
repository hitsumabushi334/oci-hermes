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


def test_validator_rejects_secret_material_in_configuration(tmp_path: Path) -> None:
    """Break caught: a deploy key is copied into versioned model configuration."""
    clone = clone_design(tmp_path)
    models_path = clone / "config" / "models.yml"
    models = yaml.safe_load(models_path.read_text(encoding="utf-8"))
    models["providers"]["cursor"]["api_key"] = "sk-live-secret-value"
    models_path.write_text(
        yaml.safe_dump(models, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    result = run_validator(clone)

    assert result.returncode == 1
    assert "secret" in result.stdout.lower()
