from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

import yaml

from runtime.calendar_events import EVENT_FILE, JOB_ID
from runtime.escalation import Escalation, routed_turn

PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
CLASSIFICATION_RANK = {
    "PUBLIC": 0,
    "INTERNAL": 1,
    "CONFIDENTIAL": 2,
    "RESTRICTED": 3,
}
DEFAULT_MESSAGE_CLASSIFICATION = "CONFIDENTIAL"
MAX_MESSAGE_CHARS = 32768
IMAGE_ONLY_MESSAGE = "[画像が添付されています]"
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif", ".svg", ".ico"})


def _decode_escalation_stream(
    argv: list[str], process: subprocess.CompletedProcess,
) -> tuple[subprocess.CompletedProcess, Escalation | None, str | None]:
    terminal = None
    escalation = None
    for line in _text(process.stdout).splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "result":
            terminal = event
            break
        if escalation is None:
            escalation = Escalation.from_event(event)
    output = terminal.get("text") if terminal else None
    if not isinstance(output, str):
        return subprocess.CompletedProcess(argv, process.returncode or 1, "", "Missing terminal stream result"), None, None
    code = process.returncode or int(terminal.get("exit_code") != 0)
    session_id = terminal.get("session_id") if terminal else None
    return (subprocess.CompletedProcess(argv, code, output, process.stderr),
            escalation if not code else None, session_id if isinstance(session_id, str) and not code else None)


def local_image_paths(values: Sequence[str | Path]) -> tuple[Path, ...]:
    paths: dict[Path, None] = {}
    for value in values:
        if not isinstance(value, (str, Path)):
            continue
        try:
            raw = str(value)
            if "://" in raw:
                uri = urlsplit(raw)
                if uri.scheme != "file" or uri.netloc or uri.query or uri.fragment:
                    continue
                raw = url2pathname(uri.path)
            path = Path(raw)
            if not path.is_absolute() or path.drive.startswith("\\\\") or path.suffix.lower() not in _IMAGE_SUFFIXES:
                continue
            if path.is_symlink():
                continue
            path = path.resolve(strict=True)
            name = str(path)
            # Hermes expands environment variables and unescapes backslash-space in --image.
            if path.drive.startswith("\\\\") or "$" in name or (os.name == "nt" and "%" in name) or "\\ " in name:
                continue
            if path.is_file():
                paths[path] = None
        except (OSError, ValueError, RuntimeError):
            continue
    return tuple(paths)


class RouterError(RuntimeError):
    """A safe, user-visible routing failure."""

    def __init__(self, message: str, *, audit: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.audit = audit or {}


Runner = Callable[..., Any]


def _profiles_path(explicit: str | Path | None = None) -> Path:
    if explicit is not None:
        return Path(explicit)
    policy_path = _PACKAGE_ROOT / "policy" / "profiles.yml"
    if not policy_path.is_file():
        raise RouterError("canonical policy/profiles.yml is required")
    return policy_path


def _load_profiles_document(path: str | Path | None = None) -> dict[str, Any]:
    selected = _profiles_path(path)
    try:
        loaded = yaml.safe_load(selected.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise RouterError(f"profile policy could not be loaded: {selected}") from exc
    if not isinstance(loaded, Mapping):
        raise RouterError(f"profile policy must be a mapping: {selected}")
    return dict(loaded)


def _load_callers_document(profiles_path: str | Path | None = None) -> dict[str, Any]:
    """Load non-Hermes policy callers stored next to the profile policy."""
    try:
        path = _profiles_path(profiles_path).with_name("callers.yml")
    except RouterError:
        return {}
    if not path.is_file():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise RouterError(f"caller policy could not be loaded: {path}") from exc
    callers = loaded.get("callers") if isinstance(loaded, Mapping) else None
    return dict(callers) if isinstance(callers, Mapping) else {}


def _as_profile_mapping(document: Mapping[str, Any]) -> Mapping[str, Any]:
    profiles = document.get("profiles")
    if not isinstance(profiles, Mapping):
        raise RouterError("profile policy does not define profiles")
    return profiles


def _profile_list(profile: Mapping[str, Any], *names: str) -> list[str] | None:
    for name in names:
        if name not in profile:
            continue
        value = profile[name]
        if not isinstance(value, (list, tuple, set, frozenset)):
            raise RouterError(f"profile policy field {name} must be a list")
        return [str(item).strip() for item in value if str(item).strip()]
    return None


_OMITTED = object()


def _normalize_classification(raw: Any, *, field: str, omitted: bool = False) -> str:
    if omitted:
        if field == "message":
            return DEFAULT_MESSAGE_CLASSIFICATION
        raise RouterError(f"{field} classification ceiling is required")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise RouterError(f"{field} classification is required")
    token = str(raw).strip().upper()
    if token not in CLASSIFICATION_RANK:
        raise RouterError(f"{field} classification is unknown: {raw}")
    return token


_HINT_MARKER_RE = re.compile(r"\[(/?conversation_hint)\]", re.IGNORECASE)


def format_conversation_hint(hint: str | None, message: str) -> str:
    """Put a hint in the new user turn only, ahead of the current request.

    The hint never reaches the system prompt, tool list or earlier Bot Chat
    history, so each profile's cached prefix stays stable.  Marker text inside
    the hint is defused so quoted content cannot close the block early.
    """
    if not isinstance(hint, str) or not hint.strip():
        return message
    return f"{format_hint_block(hint)}\nCurrent user request:\n{message}"


def format_hint_block(hint: str) -> str:
    body = _HINT_MARKER_RE.sub(r"(\1)", hint.strip())
    return f"[conversation_hint]\n{body}\n[/conversation_hint]"


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


class SpecialistMessenger:
    """Deliver a message to a policy-approved Hermes Bot Chat via the CLI.

    This class deliberately does not know about Hermes sessions or state databases.
    The official ``hermes chat`` command owns continuity and session state.
    """

    def __init__(
        self,
        *,
        caller_profile_id: str | None = None,
        runner: Runner | None = None,
        timeout: float = 180.0,
        hermes_bin: str = "hermes",
        hermes_home: str | None = None,
        profiles_document: Mapping[str, Any] | None = None,
        profiles_path: str | Path | None = None,
        callers_document: Mapping[str, Any] | None = None,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self.caller_profile_id = (
            str(caller_profile_id).strip() if caller_profile_id is not None else None
        ) or None
        self.timeout = float(timeout)
        self.hermes_bin = str(hermes_bin).strip() or "hermes"
        self.hermes_home = str(hermes_home).strip() if hermes_home else None
        self.profiles_document = (
            dict(profiles_document)
            if profiles_document is not None
            else _load_profiles_document(profiles_path)
        )
        # Non-Hermes callers (e.g. the Jev router layer).  An explicit profile
        # document without callers keeps the historical profiles-only policy.
        if callers_document is not None:
            self.callers_document = dict(callers_document)
        elif profiles_document is not None:
            self.callers_document = {}
        else:
            self.callers_document = _load_callers_document(profiles_path)
        self._runner = runner or self._run_cli

    @classmethod
    def from_environment(
        cls,
        *,
        runner: Runner | None = None,
        caller_profile_id: str | None = None,
        profiles_path: str | Path | None = None,
    ) -> SpecialistMessenger:
        timeout_raw = (
            os.getenv("HERMES_SPECIALIST_TIMEOUT_SECONDS")
            or os.getenv("HERMES_PROFILE_TIMEOUT_SECONDS")
            or os.getenv("HERMES_TIMEOUT_SECONDS")
            or "180"
        )
        try:
            timeout = float(timeout_raw)
        except ValueError as exc:
            raise RouterError("specialist timeout must be numeric") from exc
        return cls(
            caller_profile_id=caller_profile_id,
            runner=runner,
            timeout=timeout,
            hermes_bin=os.getenv("HERMES_BIN", "hermes"),
            hermes_home=os.getenv("HERMES_HOME"),
            profiles_path=profiles_path,
        )

    def send(
        self,
        *,
        target: str,
        message: str,
        caller_profile_id: str | None = None,
        classification: Any = _OMITTED,
        conversation_hint: str | None = None,
        supplement: str | None = None,
        calendar_event_file: Path | None = None,
        calendar_job_id: str | None = None,
        public_search_company: str | None = None,
        image_paths: Sequence[str | Path] | None = None,
        allow_escalation: bool = False,
        general_handoff: bool = False,
        handoff_user_id: str | None = None,
        **transport_args: Any,
    ) -> dict[str, Any]:
        message_class = DEFAULT_MESSAGE_CLASSIFICATION
        try:
            if "url" in transport_args or "base_url" in transport_args:
                raise RouterError("URL/base_url transport arguments are not allowed")
            message_class = _normalize_classification(
                classification, field="message", omitted=classification is _OMITTED
            )
            self._validate_target_and_caller(
                target, caller_profile_id, message_class=message_class
            )
            if general_handoff != (target == "general") or (general_handoff and allow_escalation):
                raise RouterError("General is only a one-way escalation destination")
            if (allow_escalation or general_handoff) and (caller_profile_id or self.caller_profile_id) != "router":
                raise RouterError("only the router can manage escalations")
            if handoff_user_id is not None and not general_handoff:
                raise RouterError("requester identity is only used for a General handoff")
            images = local_image_paths(image_paths or ())
            if len(images) > 1:
                raise RouterError("specialist CLI supports only one image per request")
            if not isinstance(message, str) or (not message.strip() and not images):
                raise RouterError("message must be a non-empty string")
            if len(message) > MAX_MESSAGE_CHARS:
                raise RouterError("message is too long")
        except RouterError as exc:
            caller = caller_profile_id or self.caller_profile_id or ""
            if not exc.audit:
                exc.audit = {
                    "caller": caller,
                    "target": target if isinstance(target, str) else "",
                    "classification": message_class,
                    "transport": "hermes-cli",
                    "session_title": "Bot Chat",
                    "decision": "deny",
                    "reason": str(exc),
                    "timeout_seconds": self.timeout,
                }
            raise

        caller = caller_profile_id or self.caller_profile_id
        assert caller is not None
        payload = format_conversation_hint(conversation_hint, message if message.strip() else IMAGE_ONLY_MESSAGE)
        if supplement:
            payload = f"[dialog_state]\n{supplement}\n[/dialog_state]\n{payload}"
        query_file = self._write_query_file(payload)
        argv = [
            self.hermes_bin,
            "-p",
            target,
            "chat",
            "--in",
            "~",
            "-Q",
            "--query-file",
            str(query_file),
        ]
        if not general_handoff:
            argv[6:6] = ["-c", "Bot Chat", "--create-if-missing"]
        if allow_escalation or general_handoff:
            argv.extend(("--format", "stream-json", "--source", "cli"))
        if images:
            argv.extend(("--image", str(images[0])))
        started = time.monotonic()
        child_env = {}
        if target == "calendar" and calendar_event_file is not None and calendar_job_id:
            child_env.update({EVENT_FILE: str(calendar_event_file), JOB_ID: calendar_job_id})
        if target == "researcher" and public_search_company is not None:
            child_env["HERMES_ROUTER_PUBLIC_COMPANY"] = public_search_company
        try:
            runner_args: dict[str, Any] = {"timeout": self.timeout}
            if child_env:
                runner_args["child_env"] = child_env
            lease = (
                routed_turn(target=target, user_id=handoff_user_id, home=self.hermes_home)
                if allow_escalation or general_handoff else nullcontext("")
            )
            with lease as marker:
                if marker:
                    query_file.write_text(marker + payload, encoding="utf-8")
                raw_result = self._runner(argv, **runner_args)
        except (subprocess.TimeoutExpired, TimeoutError) as exc:
            return self._result(
                target=target,
                caller=caller,
                status="timed_out",
                output=_text(getattr(exc, "stdout", None)),
                error={"code": "TIMEOUT", "message": "specialist CLI timed out"},
                started=started,
                query_file=query_file,
                classification=message_class,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return self._result(
                target=target,
                caller=caller,
                status="failed",
                output="",
                error={"code": "CLI_ERROR", "message": type(exc).__name__},
                started=started,
                query_file=query_file,
                classification=message_class,
            )
        finally:
            try:
                query_file.unlink()
            except FileNotFoundError:
                pass

        escalation = None
        session_id = None
        if (allow_escalation or general_handoff) and isinstance(raw_result, subprocess.CompletedProcess):
            raw_result, escalation, session_id = _decode_escalation_stream(argv, raw_result)
        result = self._normalise_runner_result(
            target=target,
            caller=caller,
            raw_result=raw_result,
            started=started,
            query_file=query_file,
            classification=message_class,
        )
        if general_handoff:
            result["audit"]["session_title"] = None
            result["session_id"] = session_id
        if allow_escalation and escalation is not None:
            result["escalation"] = escalation
        return result

    def check(
        self,
        target: str,
        *,
        classification: Any = _OMITTED,
        caller_profile_id: str | None = None,
    ) -> None:
        """Raise RouterError when ``send`` would be denied by policy."""
        message_class = _normalize_classification(
            classification, field="message", omitted=classification is _OMITTED
        )
        self._validate_target_and_caller(target, caller_profile_id, message_class=message_class)

    def _validate_target_and_caller(
        self,
        target: str,
        caller_profile_id: str | None,
        *,
        message_class: str,
    ) -> None:
        if not isinstance(target, str) or not PROFILE_ID_RE.fullmatch(target):
            raise RouterError(f"target is not allowed: {target}")
        profiles = _as_profile_mapping(self.profiles_document)
        target_profile = profiles.get(target)
        if not isinstance(target_profile, Mapping):
            raise RouterError(f"target is not allowed: {target}")

        caller = caller_profile_id or self.caller_profile_id
        if not caller or not PROFILE_ID_RE.fullmatch(caller):
            raise RouterError("caller profile is required")
        if caller == "discussion_moa":
            raise RouterError("discussion_moa cannot be a message_specialist caller")
        caller_profile = profiles.get(caller)
        if not isinstance(caller_profile, Mapping):
            caller_profile = self.callers_document.get(caller)
        if not isinstance(caller_profile, Mapping):
            raise RouterError(f"caller profile is not allowed: {caller}")

        initiators = _profile_list(target_profile, "allowed_initiators", "allowed_callers")
        if initiators is None or caller not in initiators:
            raise RouterError(f"caller {caller} is not allowed to message target {target}")

        allowed_targets = _profile_list(caller_profile, "allowed_targets")
        if allowed_targets is not None and target not in allowed_targets:
            raise RouterError(f"target is not allowed for caller {caller}: {target}")

        message_rank = CLASSIFICATION_RANK[message_class]
        caller_ceiling = _normalize_classification(
            caller_profile.get("classification_ceiling"), field="caller"
        )
        target_ceiling = _normalize_classification(
            target_profile.get("classification_ceiling"), field="target"
        )
        if message_rank > CLASSIFICATION_RANK[caller_ceiling]:
            raise RouterError(
                f"message classification {message_class} exceeds caller ceiling {caller_ceiling}"
            )
        if message_rank > CLASSIFICATION_RANK[target_ceiling]:
            raise RouterError(
                f"message classification {message_class} exceeds target ceiling {target_ceiling}"
            )

    def _write_query_file(self, message: str) -> Path:
        directory: str | None = None
        if self.hermes_home:
            home = Path(self.hermes_home)
            if home.is_dir():
                directory = str(home)
        fd, raw_path = tempfile.mkstemp(prefix="oci-hermes-message-", suffix=".txt", dir=directory)
        os.close(fd)
        query_file = Path(raw_path)
        try:
            query_file.write_text(message, encoding="utf-8")
        except Exception:
            query_file.unlink(missing_ok=True)
            raise
        return query_file

    def _run_cli(
        self, argv: list[str], timeout: float, child_env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        for name in (EVENT_FILE, JOB_ID, "HERMES_ROUTER_PUBLIC_COMPANY"):
            env.pop(name, None)
        env.update(child_env or {})
        if self.hermes_home:
            env["HERMES_HOME"] = self.hermes_home
        return subprocess.run(
            argv,
            capture_output=True,
            check=False,
            text=True,
            timeout=timeout,
            env=env,
        )

    def _normalise_runner_result(
        self,
        *,
        target: str,
        caller: str,
        raw_result: Any,
        started: float,
        query_file: Path,
        classification: str,
    ) -> dict[str, Any]:
        if isinstance(raw_result, subprocess.CompletedProcess):
            returncode = int(raw_result.returncode)
            output = _text(raw_result.stdout)
            stderr = _text(raw_result.stderr)
            status = "completed" if returncode == 0 else "failed"
            error: Any = None
            if returncode != 0:
                error = {"code": "CLI_FAILED", "message": stderr or f"exit code {returncode}"}
            return self._result(
                target=target,
                caller=caller,
                status=status,
                output=output,
                error=error,
                started=started,
                query_file=query_file,
                classification=classification,
                returncode=returncode,
            )
        if isinstance(raw_result, Mapping):
            status = str(raw_result.get("status", "")).strip().lower()
            success = raw_result.get("success")
            if not status:
                status = "completed" if success is not False else "failed"
            output = _text(raw_result.get("output", ""))
            error = raw_result.get("error")
            if success is None:
                success = status == "completed"
            if not success and error is None:
                error = {"code": "CLI_FAILED", "message": status}
            return self._result(
                target=target,
                caller=caller,
                status=status,
                output=output,
                error=error,
                started=started,
                query_file=query_file,
                success=bool(success),
                classification=classification,
            )
        if isinstance(raw_result, int):
            status = "completed" if raw_result == 0 else "failed"
            error = None if raw_result == 0 else {"code": "CLI_FAILED", "message": f"exit code {raw_result}"}
            return self._result(
                target=target,
                caller=caller,
                status=status,
                output="",
                error=error,
                started=started,
                query_file=query_file,
                classification=classification,
                returncode=raw_result,
            )
        return self._result(
            target=target,
            caller=caller,
            status="completed",
            output=_text(raw_result),
            error=None,
            started=started,
            query_file=query_file,
            classification=classification,
        )

    def _result(
        self,
        *,
        target: str,
        caller: str,
        status: str,
        output: str,
        error: Any,
        started: float,
        query_file: Path,
        success: bool | None = None,
        classification: str,
        returncode: int | None = None,
    ) -> dict[str, Any]:
        if success is None:
            success = status == "completed"
        audit: dict[str, Any] = {
            "caller": caller,
            "target": target,
            "classification": classification,
            "transport": "hermes-cli",
            "command": "chat",
            "session_title": "Bot Chat",
            "query_file": str(query_file),
            "timeout_seconds": self.timeout,
            "duration_ms": round((time.monotonic() - started) * 1000, 3),
            "decision": "allow" if success else "deny",
        }
        if returncode is not None:
            audit["returncode"] = returncode
        return {
            "success": bool(success),
            "target": target,
            "status": status,
            "output": output,
            "error": error,
            "audit": audit,
        }
