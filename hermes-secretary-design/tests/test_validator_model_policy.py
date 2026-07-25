from pathlib import Path
import shutil
import subprocess
import sys

import yaml


ROOT = Path(__file__).parents[1]
VALIDATOR = ROOT / "scripts" / "validate_artifacts.py"


def test_confidential_cursor_alias_requires_explicit_certification(tmp_path: Path) -> None:
    """Break caught: a Cursor alias gains confidential access without a certification scope."""
    clone = tmp_path / "design"
    shutil.copytree(ROOT, clone)
    models_path = clone / "config" / "models.yml"
    models = yaml.safe_load(models_path.read_text(encoding="utf-8"))
    models["model_aliases"]["cursor-confidential@1"].pop("certification_scope")
    models_path.write_text(
        yaml.safe_dump(models, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(clone)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "certification" in result.stdout.lower()
