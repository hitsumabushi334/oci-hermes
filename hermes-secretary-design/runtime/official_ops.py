from __future__ import annotations

"""Typed Hermes 0.21.6 official operations for Bot Admin apply.

The model never supplies argv. Each operation maps to a fixed CLI shape that
has been cross-checked against the Hermes 0.21.6 parsers
(``hermes_cli/subcommands/{profile,gateway,config,cron,plugins,logs,
computer_use_screen}.py``, tag 2026.9.24).  Unsupported actions fail closed
rather than silently executing a different command.

Every apply runs against the live gateway home (``runtime_home``, canonical
``/var/lib/hermes``): named profiles, the multiplex gateway's control socket,
plugins and Bot Desktop screens only exist there.  The subprocess environment
stays secret-free; ``HOME`` and ``cwd`` are the pinned control-plane home.

After a CLI succeeds ``verify`` runs a read-only CLI probe in the same home
(``profile list``, ``gateway list``/``status``, ``config get``, ``cron list``,
``plugins list --json``, ``computer-use screen status --json``).  ``verified``
is true only when the probe output positively matches the intended state.
Model clear instead checks raw live-profile YAML for absence of its override;
``config get`` resolves inherited values and cannot verify removal.
"""

import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
_DESCRIPTION_RE = re.compile(r"^[\w .,:;/+()-]{1,200}$")
_SCHEDULE_RE = re.compile(r"^[\w *,/:-]{1,120}$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9._@+/-]{1,200}$")
_JOB_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,127}$")
PLUGIN_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
PLUGIN_IDENTIFIER_RE = re.compile(
    r"^(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}"
    r"|https://[A-Za-z0-9.-]{1,253}/[A-Za-z0-9._/-]{1,300})$"
)
GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# Non-secret per-profile config keys Bot Admin may change with
# ``hermes -p <id> config set``.  Both exist in Hermes 0.21.6 DEFAULT_CONFIG
# (hermes_cli/config_defaults.py: display.personality, agent.max_turns).
# ``model.default`` has its own typed ``model`` operation.
PROFILE_CONFIG_KEYS: dict[str, re.Pattern[str]] = {
    "display.personality": re.compile(r"^[a-z][a-z0-9_-]{0,63}$"),
    "agent.max_turns": re.compile(r"^[1-9][0-9]{0,3}$"),
}

SCREEN_GUIDANCE = (
    "Hermes Desktop からゲートウェイへ SSH トンネル経由で接続してください（公開ポートは開けません）。"
    "Screen ペインの Take over で操作を引き取り、終わったら Hand back で bot に返します。"
)

# Lines Hermes prints when a multiplex host did not confirm serve/unserve.
_NOT_CONFIRMED = "not confirmed"

_REDACTION = re.compile(
    r"(?i)(authorization|cookie|token|secret|password|api[_-]?key)(\s*[:=]\s*)[^\s,;]+"
)
_BEARER = re.compile(r"(?i)\b(bearer|bot)\s+[A-Za-z0-9._~+/=-]{16,}")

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
DEFAULT_RUNTIME_HOME = "/var/lib/hermes"

Runner = Callable[[list[str], float], subprocess.CompletedProcess[str]]
Verifier = Callable[[str, Mapping[str, Any], Mapping[str, Any]], dict[str, Any]]


class OfficialOpError(ValueError):
    """A typed official operation could not be constructed or executed."""


class OfficialOpUnsupported(OfficialOpError):
    """The pinned Hermes release has no official operation for this apply."""


def redact_text(value: str, *, limit: int = 2000) -> str:
    """Mask credential-shaped values and bound the length of CLI output."""
    text = _ANSI_RE.sub("", value or "")
    text = _REDACTION.sub(r"\1\2[REDACTED]", text)
    text = _BEARER.sub(r"\1 [REDACTED]", text)
    if len(text) > limit:
        text = text[-limit:]
    return text


class OfficialHermesOps:
    """Execute allowlisted Hermes CLI operations after control-plane approval."""

    def __init__(
        self,
        *,
        hermes_bin: str | None = None,
        hermes_home: str | None = None,
        runtime_home: str | None = None,
        timeout: float = 60,
        runner: Runner | None = None,
        verifier: Verifier | None = None,
    ) -> None:
        self.hermes_bin = str(hermes_bin or os.getenv("HERMES_BIN") or "hermes").strip() or "hermes"
        self.hermes_home = pin_hermes_home(hermes_home)
        self.runtime_home = pin_runtime_home(runtime_home)
        if self.runtime_home == self.hermes_home:
            raise OfficialOpError("runtime home must differ from CONTROL_PLANE_HERMES_HOME")
        self.timeout = float(timeout)
        self._runner = runner or self._run_cli
        self._verifier = verifier

    def execute(self, operation: str, candidate: Mapping[str, Any]) -> dict[str, Any]:
        argv = argv_for(operation, candidate, hermes_bin=self.hermes_bin)
        steps = [argv]
        if operation == "tool" and _action(candidate, "") == "enable":
            # A same-named plugin from another source or revision may be installed;
            # replace it with the allowlisted pin before enabling.
            steps.insert(0, _plugin_argv(self.hermes_bin, {**candidate, "action": "install"}) + ["--force"])
        for step in steps:
            completed = self._invoke(step)
            stdout = (completed.stdout or "").strip()
            stderr = (completed.stderr or "").strip()
            result: dict[str, Any] = {
                "operation": operation,
                "argv": list(step),
                "exit_code": completed.returncode,
                "hermes_home": self.runtime_home,
            }
            if completed.returncode not in _ok_codes(operation, candidate):
                return {
                    **result,
                    "status": "failed",
                    "output": redact_text(stdout),
                    "stderr": redact_text(stderr or stdout or f"hermes exited {completed.returncode}"),
                }
        if operation == "screen":
            result["guidance"] = SCREEN_GUIDANCE
            parsed = parse_json_object(stdout)
            if parsed is not None:
                result["screen"] = parsed
        return {**result, "status": "applied", "output": redact_text(stdout)}

    def verify(
        self,
        operation: str,
        candidate: Mapping[str, Any],
        official: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Return a verification record for an executed official operation.

        ``verified`` is true only when a read-only probe in the same Hermes
        home positively shows the intended state.  Everything else (probe
        failure, unparseable output, host not confirming) is ``False`` with a
        ``reason``.
        """
        if self._verifier is not None:
            return dict(self._verifier(operation, candidate, official))
        if official.get("status") != "applied":
            return {"verified": False, "reason": "cli_exit_nonzero", "method": "none"}
        if _NOT_CONFIRMED in str(official.get("output") or ""):
            return {"verified": False, "reason": "host_not_confirmed", "method": "cli_output"}
        if operation == "model" and _action(candidate, "set_default") == "clear":
            return self._verify_model_clear(candidate)
        probe = verification_probe(operation, candidate, hermes_bin=self.hermes_bin)
        if probe is None:
            return {"verified": False, "reason": "no_verification_probe", "method": "none"}
        argv, ok_codes, check = probe
        method = "cli:" + " ".join(argv[1:])
        try:
            completed = self._invoke(argv)
        except OfficialOpError as exc:
            return {"verified": False, "reason": f"probe_failed:{exc}", "method": method}
        if completed.returncode not in ok_codes:
            return {
                "verified": False,
                "reason": f"probe_exit_{completed.returncode}",
                "method": method,
            }
        verified, reason = check(_ANSI_RE.sub("", completed.stdout or ""), completed.returncode)
        return {"verified": bool(verified), "reason": reason, "method": method}

    def _verify_model_clear(self, candidate: Mapping[str, Any]) -> dict[str, Any]:
        """Inspect raw live-profile overrides, not resolved inherited CLI values."""
        profile_id = _profile_id(candidate, "profile_id")
        path = Path(self.runtime_home) / "profiles" / profile_id / "config.yaml"
        method = "profile_config:model.default"
        try:
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
            if config is None:
                config = {}
        except (OSError, UnicodeError, yaml.YAMLError):
            return {"verified": False, "reason": "profile_config_unreadable", "method": method}
        if not isinstance(config, Mapping):
            return {"verified": False, "reason": "profile_config_unparseable", "method": method}
        model = config.get("model", {})
        if not isinstance(model, Mapping):
            return {"verified": False, "reason": "profile_config_unparseable", "method": method}
        present = "default" in model or "model.default" in config
        return {
            "verified": not present,
            "reason": "config_key_still_set" if present else "config_key_unset",
            "method": method,
        }

    def read(self, argv_tail: list[str]) -> subprocess.CompletedProcess[str]:
        """Run a read-only Hermes CLI command in the runtime home."""
        return self._invoke([self.hermes_bin, *argv_tail])

    def subprocess_env(self, source: Mapping[str, str] | None = None) -> dict[str, str]:
        """Return the secret-free environment used for official CLI apply."""
        return build_cli_env(
            source if source is not None else os.environ,
            hermes_home=self.hermes_home,
            hermes_bin=self.hermes_bin,
        )

    def _invoke(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            if self._runner == self._run_cli:
                completed = self._run_cli(argv, self.timeout, hermes_home=self.runtime_home)
            else:
                completed = self._runner(argv, self.timeout)
        except subprocess.TimeoutExpired as exc:
            raise OfficialOpError(f"hermes timed out after {self.timeout}s") from exc
        except OSError as exc:
            raise OfficialOpError(
                f"hermes could not be executed: {exc.strerror or str(exc)}"
            ) from exc
        if not isinstance(completed, subprocess.CompletedProcess):
            raise OfficialOpError("official runner returned an invalid result")
        return completed

    def _run_cli(
        self, argv: list[str], timeout: float, *, hermes_home: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        if not os.path.isdir(self.hermes_home):
            raise OfficialOpError(
                f"HERMES_HOME does not exist or is not a directory: {self.hermes_home}"
            )
        env = self.subprocess_env()
        if hermes_home is not None:
            if not os.path.isdir(hermes_home):
                raise OfficialOpError(
                    f"runtime HERMES_HOME does not exist or is not a directory: {hermes_home}"
                )
            env["HERMES_HOME"] = hermes_home
        return subprocess.run(
            argv,
            capture_output=True,
            check=False,
            text=True,
            timeout=timeout,
            shell=False,
            env=env,
            cwd=self.hermes_home,
        )


def run_readonly(
    argv_tail: list[str],
    *,
    hermes_bin: str | None = None,
    runtime_home: str | None = None,
    timeout: float = 30,
    runner: Runner | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a read-only Hermes CLI command (ops observation) in the runtime home.

    The environment is the same secret-free allowlist as apply; ``HOME`` and
    ``HERMES_HOME`` are the runtime home.
    """
    binary = str(hermes_bin or os.getenv("HERMES_BIN") or "hermes").strip() or "hermes"
    if any(ch.isspace() for ch in binary):
        raise OfficialOpError("HERMES_BIN is invalid")
    argv = [binary, *argv_tail]
    if runner is not None:
        return runner(argv, timeout)
    home = pin_runtime_home(runtime_home)
    if not os.path.isdir(home):
        raise OfficialOpError(f"runtime HERMES_HOME does not exist: {home}")
    env = _cli_env(os.environ, hermes_home=home, home=home, hermes_bin=binary)
    return subprocess.run(
        argv,
        capture_output=True,
        check=False,
        text=True,
        timeout=timeout,
        shell=False,
        env=env,
        cwd=home,
    )


def pin_hermes_home(value: str | None = None) -> str:
    """Return the absolute control-plane home used as HOME/cwd for official CLI apply.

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


def pin_runtime_home(value: str | None = None) -> str:
    """Return the live gateway home (``/var/lib/hermes`` unless overridden explicitly).

    The value is never taken from the environment, so a hostile process
    environment cannot point apply at a different Hermes home.
    """
    raw = (value or "").strip() or DEFAULT_RUNTIME_HOME
    path = Path(raw)
    # PurePosixPath: the canonical POSIX default is also accepted on dev hosts.
    if not (path.is_absolute() or PurePosixPath(raw).is_absolute()) or "\x00" in raw:
        raise OfficialOpError("runtime HERMES_HOME must be an absolute path")
    resolved = path.resolve()
    if str(resolved) in {"/", "\\"}:
        raise OfficialOpError("runtime HERMES_HOME is invalid")
    return str(resolved)


def _is_secret_env_key(key: str) -> bool:
    upper = key.upper()
    return any(marker in upper for marker in _SECRET_KEY_MARKERS)


def _cli_env(
    source: Mapping[str, str], *, hermes_home: str, home: str, hermes_bin: str
) -> dict[str, str]:
    env: dict[str, str] = {}
    for key, value in source.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        if key not in _CLI_ENV_ALLOWLIST:
            continue
        if _is_secret_env_key(key):
            continue
        env[key] = value
    env["HERMES_HOME"] = hermes_home
    # A fixed HOME prevents Hermes from resolving ``~`` to the gateway user's
    # home directory where credential files may live.
    env["HOME"] = home
    bin_dir = os.path.dirname(hermes_bin)
    path = _SAFE_PATH
    if bin_dir and bin_dir not in path.split(os.pathsep):
        path = bin_dir + os.pathsep + path
    env["PATH"] = path
    return env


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
    return _cli_env(source, hermes_home=pinned, home=pinned, hermes_bin=hermes_bin)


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
    if operation == "tool":
        return _plugin_argv(hermes_bin, candidate)
    if operation == "gateway":
        return _gateway_argv(hermes_bin, candidate)
    if operation == "screen":
        return _screen_argv(hermes_bin, candidate)
    raise OfficialOpError(f"operation is not allowlisted: {operation}")


def _ok_codes(operation: str, candidate: Mapping[str, Any]) -> frozenset[int]:
    # `computer-use screen status` exits 1 when the screen is not running.
    if operation == "screen" and _action(candidate, "status") == "status":
        return frozenset({0, 1})
    return frozenset({0})


def _action(candidate: Mapping[str, Any], default: str) -> str:
    return str(candidate.get("action") or default).strip().lower()


def _profile_id(candidate: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = candidate.get(key)
        if isinstance(value, str) and PROFILE_ID_RE.fullmatch(value):
            return value
    raise OfficialOpError("a valid profile_id or bot_id is required")


def _named_profile(candidate: Mapping[str, Any], *keys: str) -> str:
    profile_id = _profile_id(candidate, *keys)
    if profile_id == "default":
        raise OfficialOpError("the default (host) profile is not addressable here")
    return profile_id


def _profile_argv(hermes_bin: str, candidate: Mapping[str, Any]) -> list[str]:
    action = _action(candidate, "create")
    if action == "create":
        profile_id = _named_profile(candidate, "profile_id", "bot_id", "id")
        argv = [hermes_bin, "profile", "create", profile_id]
        description = candidate.get("purpose") or candidate.get("display_name") or candidate.get("description")
        if description is not None:
            if not isinstance(description, str) or not _DESCRIPTION_RE.fullmatch(description.strip()):
                raise OfficialOpError("description contains unsupported characters")
            argv.extend(["--description", description.strip()])
        return argv
    if action == "clone":
        # Hermes 0.21.6 ``--clone`` copies config.yaml and .env into the new
        # profile.  Clone is unsupported to avoid duplicating secrets into a
        # Bot-Admin-created profile.
        raise OfficialOpUnsupported(
            "Hermes 0.21.6 profile --clone copies .env credentials; "
            "credential-free clone is not available on this pin."
        )
    profile_id = _named_profile(candidate, "profile_id", "bot_id", "id")
    if action == "delete":
        return [hermes_bin, "profile", "delete", profile_id, "--yes"]
    if action == "disable":
        # Multiplex park: writes gateway.parked and unserves only this profile
        # (hermes_cli/gateway_profile_lifecycle.py).  Never --all/--force.
        return [hermes_bin, "-p", profile_id, "gateway", "stop"]
    if action == "enable":
        return [hermes_bin, "-p", profile_id, "gateway", "start"]
    if action == "update":
        key, value = _profile_config_pair(candidate)
        return [hermes_bin, "-p", profile_id, "config", "set", key, value]
    raise OfficialOpError(f"unsupported profile action: {action}")


def _profile_config_pair(candidate: Mapping[str, Any]) -> tuple[str, str]:
    key = candidate.get("key")
    if not isinstance(key, str) or key not in PROFILE_CONFIG_KEYS:
        raise OfficialOpError(f"profile config key {key!r} is not allowlisted")
    value = candidate.get("value")
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise OfficialOpError("profile config value must be a string or integer")
    normalized = str(value).strip()
    if not PROFILE_CONFIG_KEYS[key].fullmatch(normalized):
        raise OfficialOpError(f"value for {key} contains unsupported characters")
    return key, normalized


def _model_argv(hermes_bin: str, candidate: Mapping[str, Any]) -> list[str]:
    profile_id = _named_profile(candidate, "profile_id")
    action = _action(candidate, "set_default")
    if action == "clear":
        return [hermes_bin, "-p", profile_id, "config", "unset", "model.default"]
    if action not in {"select", "set_default"}:
        raise OfficialOpError(f"unsupported model action: {action}")
    model = candidate.get("model") or candidate.get("alias")
    if not isinstance(model, str) or not _MODEL_RE.fullmatch(model.strip()):
        raise OfficialOpError("a valid model identifier is required")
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


def _plugin_argv(hermes_bin: str, candidate: Mapping[str, Any]) -> list[str]:
    profile_id = _named_profile(candidate, "profile_id")
    name = candidate.get("plugin")
    if not isinstance(name, str) or not PLUGIN_NAME_RE.fullmatch(name):
        raise OfficialOpError("a valid plugin name is required")
    action = _action(candidate, "")
    prefix = [hermes_bin, "-p", profile_id, "plugins"]
    if action == "install":
        identifier = candidate.get("identifier")
        ref = candidate.get("ref")
        if not isinstance(identifier, str) or not PLUGIN_IDENTIFIER_RE.fullmatch(identifier):
            raise OfficialOpError("plugin identifier is not an allowlisted source")
        if not isinstance(ref, str) or not GIT_SHA_RE.fullmatch(ref):
            raise OfficialOpError("plugin install requires a pinned 40-character commit SHA")
        deps = "--yes-deps" if candidate.get("allow_python_deps") is True else "--no-deps"
        # Installed disabled; enabling is a separate, separately approved apply.
        return prefix + ["install", identifier, "--ref", ref, deps, "--no-enable"]
    if action == "enable":
        return prefix + ["enable", name, "--no-allow-tool-override"]
    if action == "disable":
        return prefix + ["disable", name]
    if action == "remove":
        return prefix + ["remove", name]
    raise OfficialOpError(f"unsupported tool action: {action or 'missing'}")


def _gateway_argv(hermes_bin: str, candidate: Mapping[str, Any]) -> list[str]:
    action = _action(candidate, "")
    if action == "restart_profile":
        profile_id = _named_profile(candidate, "profile_id")
        return [hermes_bin, "-p", profile_id, "gateway", "restart"]
    if action == "restart_service":
        raise OfficialOpError(
            "restart_service is executed by the privileged registry applier, not in-process"
        )
    raise OfficialOpError(f"unsupported gateway action: {action or 'missing'}")


def _screen_argv(hermes_bin: str, candidate: Mapping[str, Any]) -> list[str]:
    profile_id = _named_profile(candidate, "profile_id")
    action = _action(candidate, "status")
    prefix = [hermes_bin, "-p", profile_id, "computer-use", "screen"]
    if action == "status":
        return prefix + ["status", "--json"]
    if action == "start":
        return prefix + ["start"]
    if action == "stop":
        # No --force: a human holding the screen from Hermes Desktop is never yanked.
        return prefix + ["stop"]
    raise OfficialOpError(f"unsupported screen action: {action}")


# --- read-only verification ------------------------------------------------------

Check = Callable[[str, int], tuple[bool, str]]


def verification_probe(
    operation: str, candidate: Mapping[str, Any], *, hermes_bin: str
) -> tuple[list[str], frozenset[int], Check] | None:
    """Return ``(argv, accepted exit codes, check)`` for the post-apply probe."""
    ok = frozenset({0})
    if operation in {"bot", "profile"}:
        action = _action(candidate, "create")
        profile_id = _profile_id(candidate, "profile_id", "bot_id", "id")
        if action in {"create", "delete"}:
            want = action == "create"

            def check_list(text: str, _rc: int) -> tuple[bool, str]:
                listed = profile_listed(text, profile_id)
                if listed is None:
                    return False, "profile_list_unparseable"
                if listed == want:
                    return True, "profile_listed" if want else "profile_absent"
                return False, "profile_not_listed" if want else "profile_still_listed"

            return [hermes_bin, "profile", "list"], ok, check_list
        if action == "disable":

            def check_parked(text: str, _rc: int) -> tuple[bool, str]:
                if f"Profile '{profile_id}': parked" in text:
                    return True, "profile_parked"
                return False, "profile_not_parked"

            return [hermes_bin, "-p", profile_id, "gateway", "status"], frozenset({0, 1}), check_parked
        if action == "enable":
            return [hermes_bin, "gateway", "list"], ok, _check_gateway_running(profile_id)
        if action == "update":
            key, value = _profile_config_pair(candidate)
            return (
                [hermes_bin, "-p", profile_id, "config", "get", key],
                ok,
                _check_config_value(value),
            )
        return None
    if operation == "model":
        profile_id = _profile_id(candidate, "profile_id")
        argv = [hermes_bin, "-p", profile_id, "config", "get", "model.default"]
        if _action(candidate, "set_default") == "clear":
            # OfficialHermesOps verifies the raw live-profile config instead.
            return None
        model = str(candidate.get("model") or candidate.get("alias") or "").strip()
        return argv, ok, _check_config_value(model)
    if operation == "cron":
        name = str(candidate.get("name") or "")
        action = _action(candidate, "create")
        target = candidate.get("target_profile")
        prefix = [hermes_bin]
        if isinstance(target, str) and PROFILE_ID_RE.fullmatch(target):
            prefix.extend(["-p", target])
        expected = {"create": "paused", "pause": "paused", "resume": "active", "remove": None}.get(action, "?")

        def check_cron(text: str, _rc: int) -> tuple[bool, str]:
            jobs = parse_cron_list(text)
            if jobs is None:
                return False, "cron_list_unparseable"
            if expected is None:
                return (name not in jobs), ("cron_absent" if name not in jobs else "cron_still_listed")
            state = jobs.get(name)
            if state == expected:
                return True, f"cron_{expected}"
            return False, f"cron_state_{state or 'missing'}"

        return prefix + ["cron", "list", "--all"], ok, check_cron
    if operation == "tool":
        profile_id = _profile_id(candidate, "profile_id")
        name = str(candidate.get("plugin") or "")
        action = _action(candidate, "")

        def check_plugin(text: str, _rc: int) -> tuple[bool, str]:
            plugins = parse_plugins_json(text)
            if plugins is None:
                return False, "plugins_list_unparseable"
            status = plugins.get(name)
            if action == "remove":
                return (status is None), ("plugin_absent" if status is None else "plugin_still_installed")
            if status is None:
                return False, "plugin_not_installed"
            if action == "install":
                return True, f"plugin_installed_{status.replace(' ', '_')}"
            if action == "enable":
                return (status == "enabled"), ("plugin_enabled" if status == "enabled" else f"plugin_{status}")
            if action == "disable":
                return (status != "enabled"), ("plugin_disabled" if status != "enabled" else "plugin_still_enabled")
            return False, "unknown_tool_action"

        return [hermes_bin, "-p", profile_id, "plugins", "list", "--json"], ok, check_plugin
    if operation == "gateway" and _action(candidate, "") == "restart_profile":
        profile_id = _profile_id(candidate, "profile_id")
        return [hermes_bin, "gateway", "list"], ok, _check_gateway_running(profile_id)
    if operation == "screen":
        profile_id = _profile_id(candidate, "profile_id")
        action = _action(candidate, "status")

        def check_screen(text: str, _rc: int) -> tuple[bool, str]:
            status = parse_json_object(text)
            if status is None or "running" not in status:
                return False, "screen_status_unparseable"
            running = bool(status.get("running"))
            if action == "start":
                return running, "screen_running" if running else "screen_not_running"
            if action == "stop":
                return (not running), "screen_stopped" if not running else "screen_still_running"
            return True, "screen_running" if running else "screen_stopped"

        return (
            [hermes_bin, "-p", profile_id, "computer-use", "screen", "status", "--json"],
            frozenset({0, 1}),
            check_screen,
        )
    return None


def _check_gateway_running(profile_id: str) -> Check:
    def check(text: str, _rc: int) -> tuple[bool, str]:
        gateways = parse_gateway_list(text)
        if gateways is None:
            return False, "gateway_list_unparseable"
        running = gateways.get(profile_id)
        if running is True:
            return True, "profile_served"
        return False, "profile_not_running" if running is False else "profile_not_listed"

    return check


def _check_config_value(expected: str) -> Check:
    def check(text: str, _rc: int) -> tuple[bool, str]:
        actual = text.strip()
        if actual == expected:
            return True, "config_value_matches"
        return False, "config_value_mismatch"

    return check


# Profile cell is either a bare id (``◆default``) or ``Display label (id)``;
# label words are single-space separated, so later columns never match.
_PROFILE_CELL_RE = re.compile(
    r"^(?:(?:\S+ )*?\S+ \((?P<labelled>[^()\s]+)\)|(?P<bare>[^\s()]+))(?:\s|$)"
)


def _profile_row_id(line: str) -> str | None:
    """Canonical profile id from one ``hermes profile list`` row."""
    match = _PROFILE_CELL_RE.match(line.lstrip().lstrip("◆").lstrip())
    if match is None:
        return None
    return match.group("labelled") or match.group("bare")


def profile_listed(text: str, profile_id: str) -> bool | None:
    """Parse ``hermes profile list``; ``None`` when the table is not recognisable."""
    clean = _ANSI_RE.sub("", text)
    if "No profiles found." in clean:
        return False
    lines = clean.splitlines()
    header = next(
        (index for index, line in enumerate(lines) if "Profile" in line and "Gateway" in line),
        None,
    )
    if header is None:
        return None
    for line in lines[header + 1 :]:
        if not line.strip() or "─" in line:
            continue
        if _profile_row_id(line) == profile_id:
            return True
    return False


_GATEWAY_ROW = re.compile(r"^\s*([✓✗])\s+(\S+)")


def parse_gateway_list(text: str) -> dict[str, bool] | None:
    """Parse ``hermes gateway list`` into ``{profile: running}``."""
    clean = _ANSI_RE.sub("", text)
    if "Gateways:" not in clean:
        return None
    result: dict[str, bool] = {}
    for line in clean.splitlines():
        match = _GATEWAY_ROW.match(line)
        if match:
            result[match.group(2)] = match.group(1) == "✓"
    return result


_CRON_HEADER = re.compile(r"^  (\S+) \[([a-z]+)\]")
_CRON_NAME = re.compile(r"^    Name:\s+(.+?)\s*$")


def parse_cron_list(text: str) -> dict[str, str] | None:
    """Parse ``hermes cron list --all`` into ``{job name: state badge}``."""
    clean = _ANSI_RE.sub("", text)
    if "No scheduled jobs" in clean:
        return {}
    if "Scheduled Jobs" not in clean:
        return None
    jobs: dict[str, str] = {}
    state: str | None = None
    for line in clean.splitlines():
        header = _CRON_HEADER.match(line)
        if header:
            state = header.group(2)
            continue
        name = _CRON_NAME.match(line)
        if name and state is not None:
            jobs[name.group(1)] = state
    return jobs


def parse_plugins_json(text: str) -> dict[str, str] | None:
    """Parse ``hermes plugins list --json`` into ``{name: status}``."""
    try:
        rows = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(rows, list):
        return None
    result: dict[str, str] = {}
    for row in rows:
        if isinstance(row, Mapping) and isinstance(row.get("name"), str):
            result[row["name"]] = str(row.get("status") or "")
    return result


def parse_json_object(text: str) -> dict[str, Any] | None:
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None
