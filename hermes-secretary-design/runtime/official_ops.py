from __future__ import annotations

"""Typed Hermes 0.21.2 official operations for Bot Admin apply.

The model never supplies argv. Each operation maps to a fixed CLI shape
that has been cross-checked against the Hermes 0.21.2 documentation
(website/docs/reference/profile-commands.md, cli-commands.md) for tag
v2026.9.11.  Unsupported or unverified actions fail closed rather than
silently executing a different command.

After a CLI succeeds a separate ``verify`` hook records whether runtime
state was confirmed.  The default verifier only validates CLI returncode;
real profile/Discord/cron state verification requires a custom verifier.
"""

import os
import re
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
_DESCRIPTION_RE = re.compile(r"^[\w .,:;/+()-]{1,200}$")
_SCHEDULE_RE = re.compile(r"^[\w *,/:-]{1,120}$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9._@+/-]{1,200}$")
_JOB_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,127}$")

# systemd EnvironmentFile may contain Discord/Gmail/Calendar/OpenCodex/Cursor
# secret paths and values.  Official CLI apply must not inherit the gateway
# process environment.  Only a tiny allowlist of non-secret variables is copied;
# PATH and HOME are rebuilt deterministically below instead.
_CLI_ENV_ALLOWLIST = frozenset(
    {
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "LC_TIME",
        "TZ",
        "TMPDIR",
        "TMP",
        "TEMP",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "HERMES_TIMEZONE",
    }
)
_SECRET_KEY_MARKERS = (
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "API_KEY",
    "PRIVATE_KEY",
    "SERVICE_ACCOUNT",
    "COOKIE",
    "AUTH",
)
# Minimal safe PATH for the subprocess.  The directory containing HERMES_BIN is
# prepended; no parent PATH is inherited so a gateway-supplied PATH cannot
# redirect helper binaries.
_SAFE_PATH = "/usr/local/bin" + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
DEFAULT_HERMES_HOME = "/var/lib/hermes-secretary/control-plane"

Runner = Callable[[list[str], float], subprocess.CompletedProcess[str]]
Verifier = Callable[[str, Mapping[str, Any], Mapping[str, Any]], dict[str, Any]]


class OfficialOpError(ValueError):
    """A typed official operation could not be constructed or executed."""


class OfficialOpUnsupported(OfficialOpError):
    """The pinned Hermes release has no official operation for this apply."""


class OfficialHermesOps:
    """Execute allowlisted Hermes CLI operations after control-plane approval."""

    def __init__(
        self,
        *,
        hermes_bin: str | None = None,
        hermes_home: str | None = None,
        timeout: float = 60,
        runner: Runner | None = None,
        verifier: Verifier | None = None,
    ) -> None:
        self.hermes_bin = str(hermes_bin or os.getenv("HERMES_BIN") or "hermes").strip() or "hermes"
        self.hermes_home = pin_hermes_home(hermes_home)
        self.timeout = float(timeout)
        self._runner = runner or self._run_cli
        self._verifier = verifier

    def execute(self, operation: str, candidate: Mapping[str, Any]) -> dict[str, Any]:
        argv = argv_for(operation, candidate, hermes_bin=self.hermes_bin)
        try:
            completed = self._runner(argv, self.timeout)
        except subprocess.TimeoutExpired as exc:
            raise OfficialOpError(
                f"hermes timed out after {self.timeout}s"
            ) from exc
        except OSError as exc:
            raise OfficialOpError(
                f"hermes could not be executed: {exc.strerror or str(exc)}"
            ) from exc
        if not isinstance(completed, subprocess.CompletedProcess):
            raise OfficialOpError("official runner returned an invalid result")
        stdout = (completed.stdout or "").strip()
        stderr = (completed.stderr or "").strip()
        if completed.returncode != 0:
            raise OfficialOpError(
                stderr or stdout or f"hermes exited {completed.returncode}"
            )
        return {
            "status": "applied",
            "operation": operation,
            "argv": list(argv),
            "output": stdout,
            "hermes_home": self.hermes_home,
        }

    def verify(
        self,
        operation: str,
        candidate: Mapping[str, Any],
        official: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Return a verification record for an executed official operation.

        CLI returncode is only an execution acknowledgement, not proof of
        runtime state.  The default implementation therefore returns
        ``verified=False`` unless a custom ``verifier`` is supplied that
        actually inspects Hermes profile state, Discord bindings, or cron
        schedules.
        """
        if self._verifier is not None:
            return dict(self._verifier(operation, candidate, official))
        if operation in {"channel", "tool"}:
            return {
                "verified": False,
                "reason": "unsupported_official_op",
                "method": "none",
            }
        # CLI returncode is execution acknowledgement, not runtime-state proof.
        # A real verifier must be supplied to claim verified=True.
        return {
            "verified": False,
            "reason": "no_runtime_verifier_configured",
            "method": "none",
        }

    def subprocess_env(self, source: Mapping[str, str] | None = None) -> dict[str, str]:
        """Return the secret-free environment used for official CLI apply."""
        return build_cli_env(
            source if source is not None else os.environ,
            hermes_home=self.hermes_home,
            hermes_bin=self.hermes_bin,
        )

    def _run_cli(self, argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if not os.path.isdir(self.hermes_home):
            raise OfficialOpError(
                f"HERMES_HOME does not exist or is not a directory: {self.hermes_home}"
            )
        return subprocess.run(
            argv,
            capture_output=True,
            check=False,
            text=True,
            timeout=timeout,
            shell=False,
            env=self.subprocess_env(),
            cwd=self.hermes_home,
        )


def pin_hermes_home(value: str | None = None) -> str:
    """Return the absolute HERMES_HOME used for official CLI apply.

    Only an explicit constructor override or ``CONTROL_PLANE_HERMES_HOME`` is
    accepted.  Environment values must be the canonical production path
    ``/var/lib/hermes-secretary/control-plane`` so they match the unit
    ``ReadWritePaths``.  The gateway ``HERMES_HOME`` is intentionally *not* a
    fallback, because that home may contain Discord/Gmail/Calendar credentials
    in its ``.env`` file.  Relative paths are rejected so apply cannot write
    into an operator home via a relative HERMES_HOME.
    """
    from_env = not (value or "").strip()
    raw = (value or "").strip() or (os.getenv("CONTROL_PLANE_HERMES_HOME") or "").strip()
    if not raw:
        raise OfficialOpError(
            "CONTROL_PLANE_HERMES_HOME is required for official CLI apply"
        )
    path = Path(raw)
    if not path.is_absolute():
        raise OfficialOpError("HERMES_HOME must be an absolute path")
    text = str(path)
    if "\x00" in text:
        raise OfficialOpError("HERMES_HOME is invalid")
    resolved = path.resolve()
    if str(resolved) in {"/", "\\"}:
        raise OfficialOpError("HERMES_HOME is invalid")
    parent = os.getenv("HERMES_HOME", "").strip()
    if parent:
        try:
            parent_resolved = str(Path(parent).resolve())
        except Exception:
            parent_resolved = parent
        if str(resolved).lower() == parent_resolved.lower():
            raise OfficialOpError(
                "CONTROL_PLANE_HERMES_HOME must not be the gateway HERMES_HOME"
            )
    if from_env and raw.rstrip("/\\") != DEFAULT_HERMES_HOME:
        raise OfficialOpError(
            "CONTROL_PLANE_HERMES_HOME must be /var/lib/hermes-secretary/control-plane"
        )
    return str(resolved)


def _is_secret_env_key(key: str) -> bool:
    upper = key.upper()
    if any(marker in upper for marker in _SECRET_KEY_MARKERS):
        return True
    return False


def build_cli_env(
    source: Mapping[str, str],
    *,
    hermes_home: str,
    hermes_bin: str = "hermes",
) -> dict[str, str]:
    """Return the secret-free environment for official CLI apply.

    ``HOME`` and ``PATH`` are not inherited from the parent; they are rebuilt
    from the pinned ``hermes_home`` and a fixed safe PATH plus the directory
    containing ``hermes_bin``.  This prevents a hostile gateway ``HOME`` from
    pointing Hermes at ``~/.hermes`` credential files or a hostile ``PATH`` from
    redirecting helper commands.
    """
    pinned = pin_hermes_home(hermes_home)
    env: dict[str, str] = {}
    for key, value in source.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        if key not in _CLI_ENV_ALLOWLIST:
            continue
        if _is_secret_env_key(key):
            continue
        env[key] = value
    env["HERMES_HOME"] = pinned
    # A fixed HOME prevents Hermes from resolving ``~`` to the gateway user's
    # home directory where credential files may live.
    env["HOME"] = pinned
    bin_dir = os.path.dirname(hermes_bin)
    path = _SAFE_PATH
    if bin_dir and bin_dir not in path.split(os.pathsep):
        path = bin_dir + os.pathsep + path
    env["PATH"] = path
    return env


def argv_for(operation: str, candidate: Mapping[str, Any], *, hermes_bin: str) -> list[str]:
    """Return the exact official argv for a typed candidate. No shell."""
    if not hermes_bin or hermes_bin != hermes_bin.strip() or any(ch.isspace() for ch in hermes_bin):
        raise OfficialOpError("HERMES_BIN is invalid")
    if operation in {"bot", "profile"}:
        return _profile_argv(hermes_bin, candidate)
    if operation == "model":
        return _model_argv(hermes_bin, candidate)
    if operation == "cron":
        return _cron_argv(hermes_bin, candidate)
    if operation == "channel":
        raise OfficialOpUnsupported(
            "Hermes 0.21.2 discord_admin has no create_channel/delete_channel action "
            "(v2026.9.11 tools/discord_tool.py _ACTION_MANIFEST). Channel lifecycle is "
            "not available on this pin."
        )
    if operation == "tool":
        raise OfficialOpUnsupported(
            "Hermes 0.21.2 has no non-interactive CLI for toolset install; "
            "`hermes tools` is an interactive curses UI and is not invoked from apply."
        )
    raise OfficialOpError(f"operation is not allowlisted: {operation}")


def _profile_id(candidate: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = candidate.get(key)
        if isinstance(value, str) and PROFILE_ID_RE.fullmatch(value):
            return value
    raise OfficialOpError("a valid profile_id or bot_id is required")


def _profile_argv(hermes_bin: str, candidate: Mapping[str, Any]) -> list[str]:
    action = str(candidate.get("action") or "create").strip().lower()
    profile_id = _profile_id(candidate, "profile_id", "bot_id", "id")
    if action in {"delete", "remove"}:
        return [hermes_bin, "profile", "delete", profile_id, "--yes"]
    if action in {"use", "enable"}:
        # Hermes 0.21.2 has no literal "enable" toggle; "use" activates a profile.
        return [hermes_bin, "profile", "use", profile_id]
    if action == "disable":
        raise OfficialOpUnsupported(
            "Hermes 0.21.2 has no disable profile subcommand. "
            "Deleting the profile is destructive; returning unsupported."
        )
    if action in {"update", "patch"}:
        raise OfficialOpUnsupported(
            "Hermes 0.21.2 config key names for profile patch are not verified "
            "against a live binary on this pin."
        )
    if action == "create":
        argv = [hermes_bin, "profile", "create", profile_id]
        description = candidate.get("purpose") or candidate.get("display_name") or candidate.get("description")
        if description is not None:
            if not isinstance(description, str) or not _DESCRIPTION_RE.fullmatch(description.strip()):
                raise OfficialOpError("description contains unsupported characters")
            argv.extend(["--description", description.strip()])
        return argv
    if action == "clone":
        # Hermes 0.21.2 ``--clone`` copies config.yaml and .env into the new
        # profile.  There is no documented credential-free clone option on this
        # pin, so clone is unsupported to avoid duplicating secrets into a
        # Bot-Admin-created profile.
        raise OfficialOpUnsupported(
            "Hermes 0.21.2 profile --clone copies .env credentials; "
            "credential-free clone is not available on this pin."
        )
    raise OfficialOpError(f"unsupported profile action: {action}")


def _profile_patch_argv(hermes_bin: str, profile_id: str, candidate: Mapping[str, Any]) -> list[str]:
    """Return argv for a single-value patch via `hermes -p <id> config set <key> <value>`.

    Only a bounded set of non-secret profile keys may be patched through this
    boundary.  Multi-key or credential-bearing patches are rejected.

    NOTE: This helper is currently unreachable because patch/update actions are
    ``OfficialOpUnsupported`` until config key names are verified against the
    pinned Hermes binary.  It is retained for the verified reopening.
    """
    patch = candidate.get("patch") or {}
    if not isinstance(patch, Mapping):
        raise OfficialOpError("patch must be an object")
    if not patch:
        raise OfficialOpError("patch requires at least one key")
    allowed = {
        "display_name": ("display.name", _DESCRIPTION_RE),
        "purpose": ("persona.description", re.compile(r"^[\w .,:;/+()!?\-]{1,1000}$")),
        "toolset_policy": ("toolsets.policy", _DESCRIPTION_RE),
        "enabled": ("enabled", re.compile(r"^(true|false)$", re.IGNORECASE)),
    }
    if len(patch) > 1:
        raise OfficialOpError("only one profile key may be patched per apply")
    key, value = next(iter(patch.items()))
    if not isinstance(key, str):
        raise OfficialOpError("patch key must be a string")
    if key not in allowed:
        raise OfficialOpError(f"patch key {key!r} is not allowlisted")
    config_key, pattern = allowed[key]
    if key == "enabled":
        normalized = "true" if value else "false"
    else:
        if not isinstance(value, str):
            raise OfficialOpError(f"patch key {key!r} requires a string value")
        normalized = value.strip()
    if not pattern.fullmatch(normalized):
        raise OfficialOpError(f"patch value for {key!r} contains unsupported characters")
    return [hermes_bin, "-p", profile_id, "config", "set", config_key, normalized]


def _model_argv(hermes_bin: str, candidate: Mapping[str, Any]) -> list[str]:
    profile_id = _profile_id(candidate, "profile_id")
    model = candidate.get("model") or candidate.get("alias")
    if not isinstance(model, str) or not _MODEL_RE.fullmatch(model.strip()):
        raise OfficialOpError("a valid model identifier is required")
    action = str(candidate.get("action") or "set_default").strip()
    if action not in {"select", "set_default"}:
        raise OfficialOpError(f"unsupported model action: {action}")
    return [hermes_bin, "-p", profile_id, "config", "set", "model.default", model.strip()]


def _cron_argv(hermes_bin: str, candidate: Mapping[str, Any]) -> list[str]:
    name = candidate.get("name")
    if not isinstance(name, str) or not _JOB_NAME_RE.fullmatch(name):
        raise OfficialOpError("a valid cron name is required")
    action = str(candidate.get("action") or "create").strip()
    target = candidate.get("target_profile")
    prefix = [hermes_bin]
    if isinstance(target, str) and PROFILE_ID_RE.fullmatch(target):
        prefix.extend(["-p", target])
    if action == "create":
        schedule = candidate.get("schedule")
        task = candidate.get("task")
        if not isinstance(schedule, str) or not _SCHEDULE_RE.fullmatch(schedule.strip()):
            raise OfficialOpError("a valid cron schedule is required")
        if not isinstance(task, str) or not task.strip() or len(task) > 4000:
            raise OfficialOpError("a valid cron task is required")
        if any(ch in task for ch in "\x00\r"):
            raise OfficialOpError("cron task contains forbidden characters")
        return prefix + ["cron", "create", schedule.strip(), task.strip(), "--name", name, "--paused"]
    if action == "pause":
        return prefix + ["cron", "pause", name]
    if action == "resume":
        return prefix + ["cron", "resume", name]
    if action == "remove":
        return prefix + ["cron", "remove", name]
    raise OfficialOpError(f"unsupported cron action: {action}")
