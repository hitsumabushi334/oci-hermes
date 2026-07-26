from pathlib import Path
import re

import yaml


ROOT = Path(__file__).parents[1]
SKIP_DIR_NAMES = frozenset({".git", ".venv", ".pytest_cache", "__pycache__", "node_modules"})

MARKDOWN_LINK = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")


def test_markdown_local_links_resolve() -> None:
    """Break caught: a design index points to a missing local deliverable."""
    broken: list[str] = []

    for document in ROOT.rglob("*.md"):
        if any(part in SKIP_DIR_NAMES for part in document.relative_to(ROOT).parts):
            continue
        text = document.read_text(encoding="utf-8")
        for raw_target in MARKDOWN_LINK.findall(text):
            target = raw_target.strip().split(maxsplit=1)[0].strip("<>")
            if (
                target.startswith(("http://", "https://", "mailto:", "#"))
                or "://" in target
            ):
                continue
            path_part = target.split("#", maxsplit=1)[0]
            if not path_part:
                continue
            if not (document.parent / path_part).resolve().exists():
                broken.append(f"{document.relative_to(ROOT)} -> {target}")

    assert broken == []


def _external_refs(value: object) -> list[str]:
    if isinstance(value, dict):
        refs = []
        for key, item in value.items():
            if key == "$ref" and isinstance(item, str) and not item.startswith("#"):
                refs.append(item)
            refs.extend(_external_refs(item))
        return refs
    if isinstance(value, list):
        return [ref for item in value for ref in _external_refs(item)]
    return []


def test_openapi_external_schema_refs_resolve() -> None:
    """Break caught: an OpenAPI contract references a missing JSON Schema."""
    broken: list[str] = []

    for document in (ROOT / "api").glob("*.yaml"):
        spec = yaml.safe_load(document.read_text(encoding="utf-8"))
        for raw_ref in _external_refs(spec):
            path_part = raw_ref.split("#", maxsplit=1)[0]
            if not (document.parent / path_part).resolve().is_file():
                broken.append(f"{document.relative_to(ROOT)} -> {raw_ref}")

    assert broken == []
