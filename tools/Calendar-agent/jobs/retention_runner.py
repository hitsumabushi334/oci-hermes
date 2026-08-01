from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

from shared_reference.repository import ReferenceRepository


def run_once(database_path: str | Path, *, now: datetime | None = None) -> int:
    """Run one idempotent retention sweep for a Calendar Agent database."""

    repository = ReferenceRepository(database_path)
    try:
        return repository.purge_expired(now=now)
    finally:
        repository.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Purge expired Calendar Agent references"
    )
    parser.add_argument("database_path", type=Path)
    args = parser.parse_args()
    print(run_once(args.database_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
