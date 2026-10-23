"""Hermes cron pre-run script for the ``github-pr-review`` job.

Installed into ``$HERMES_HOME/profiles/reviewer/scripts/`` (Hermes only runs
cron scripts from the profile's ``scripts/`` directory). Its stdout — a JSON
list of PRs whose current head SHA has no review marker yet — is injected into
the reviewer prompt, so duplicate detection is deterministic, not model-driven.
``gh`` authenticates from the environment; this file reads no credential.
"""

import os
import sys

sys.path.insert(0, os.environ.get("HERMES_SECRETARY_PREFIX", "/opt/hermes-secretary"))

from runtime.github_review import main  # noqa: E402

raise SystemExit(main(sys.argv[1:]))
