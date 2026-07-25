from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).parents[1]
VALIDATOR = ROOT / "scripts" / "validate_artifacts.py"


def test_validator_accepts_the_shipped_design_package() -> None:
    """Break caught: examples and contracts drift while individual files still parse."""
    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(ROOT)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "validation passed" in result.stdout.lower()
