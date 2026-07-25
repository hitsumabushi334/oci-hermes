from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]


def test_traceability_index_covers_every_functional_requirement() -> None:
    """Break caught: a v2.3 functional requirement has no design or verification owner."""
    index_path = ROOT / "requirements-index.yml"
    index = yaml.safe_load(index_path.read_text(encoding="utf-8"))
    requirements = {item["id"]: item for item in index["requirements"]}
    expected = {f"FR-{number:03d}" for number in range(1, 20)}

    assert expected <= requirements.keys()
    for requirement_id in expected:
        item = requirements[requirement_id]
        assert item["design_refs"]
        assert item["verification_refs"]
        assert item["status"] == "designed"


def test_traceability_index_covers_nonfunctional_and_acceptance_groups() -> None:
    """Break caught: security or acceptance groups disappear from release gates."""
    index = yaml.safe_load(
        (ROOT / "requirements-index.yml").read_text(encoding="utf-8")
    )
    requirement_ids = {item["id"] for item in index["requirements"]}

    assert {
        "SEC-12.1",
        "SEC-12.2",
        "SEC-12.3",
        "SEC-12.4",
        "SEC-12.5",
        "SEC-12.6",
        "OPS-13",
        "PERF-14",
        "AUDIT-15",
    } <= requirement_ids
    assert {f"AC-16.{number}" for number in range(1, 13)} <= requirement_ids
