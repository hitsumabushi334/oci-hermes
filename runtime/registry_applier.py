from __future__ import annotations

"""Privileged applier for approved Bot Admin registry requests.

The gateway (and Bot Admin inside it) runs as ``hermes`` and cannot write the
installed policy under ``/opt/hermes-secretary``.  Bot Admin only drops an
approved request into the spool; this module, run as root by
``hermes-secretary-registry-applier.service``, validates it against the current
files, performs the Discord side effects, writes the files atomically, re-runs
the artifact validator (rolling back on failure), regenerates the Hermes config
and restarts the gateway.
"""

import argparse
import json
import logging
import os
import re
import stat
import subprocess
import sys
import time
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

import yaml

from runtime.registry import POLICY_PROFILES, PROFILES, RegistryPlan, file_hash, validate_root

logger = logging.getLogger("oci_hermes.registry")

DEFAULT_SPOOL = Path("/var/lib/hermes-secretary/control-plane/registry-requests")
DEFAULT_ROOT = Path("/opt/hermes-secretary")
# Root-only and separate from the gateway's nonce store, so the applier
# enforces single use of an approval on its own.
DEFAULT_NONCE_DB = Path("/var/lib/hermes-secretary/registry-applier/consumed-approvals.db")
DEFAULT_RESTART_UNIT = "hermes-secretary-minimal.service"
ALLOWED_RESTART_UNITS = frozenset({DEFAULT_RESTART_UNIT})
REQUEST_ID_RE = re.compile(r"^req_[0-9]{10}_[a-f0-9]{12}$")
DISCORD_API = "https://discord.com/api/v10"
_SEND_MESSAGES = 1 << 11
_REQUEST_NAME_RE = re.compile(r"^req_[0-9]{10}_[a-f0-9]{12}\.json$")
_PENDING_RE = re.compile(r"\$\{created:([a-z0-9][a-z0-9-]{0,99})\}")


class RequestRejected(ValueError):
    """The request is not an approved, unaltered registry plan."""


def verify_request(payload: Mapping[str, Any], *, root: Path | str, approval: Any) -> None:
    """Check that ``payload`` is exactly an approved plan, and consume the approval.

    The spool is writable by the gateway user, so the applier trusts nothing in
    the request except what the approval token signs: the plan id and the
    candidate hash.  Files and Discord actions are re-planned from the candidate
    and must match exactly.
    """
    from runtime.approval_token import ApprovalValidationError
    from runtime.control_plane import REGISTRY_OPERATIONS, candidate_digest
    from runtime.registry import RegistryError

    operation = payload.get("operation")
    candidate = payload.get("candidate")
    if operation not in REGISTRY_OPERATIONS or not isinstance(candidate, Mapping):
        raise RequestRejected("request does not name a registry operation")
    try:
        digest = candidate_digest(operation, candidate)
    except Exception:
        raise RequestRejected("candidate is not a valid control-plane candidate") from None
    if payload.get("candidate_hash") != f"sha256:{digest}" or payload.get("plan_id") != f"plan_{digest[:32]}":
        raise RequestRejected("candidate does not match the approved plan")
    try:
        replanned = REGISTRY_OPERATIONS[operation](Path(root), candidate)
    except RegistryError as exc:
        raise RequestRejected(f"candidate no longer plans: {exc}") from None
    if replanned.files != payload.get("files") or replanned.discord_actions != payload.get("discord_actions"):
        raise RequestRejected("request content differs from the approved plan")
    try:
        approval.validate_and_consume(
            plan_id=payload["plan_id"],
            plan_hash=payload["candidate_hash"],
            approval_id=payload.get("approval_token"),
        )
    except ApprovalValidationError as exc:
        raise RequestRejected(f"approval rejected: {exc}") from None


class DiscordChannels(Protocol):
    def create(self, name: str) -> str: ...

    def archive(self, channel_id: str) -> None: ...


class DiscordChannelClient:
    """Minimal Discord REST client for channel lifecycle (Hermes 1.0.0 has none)."""

    def __init__(
        self,
        *,
        token: str,
        guild_id: str,
        opener: Callable[..., Any] = urllib.request.urlopen,
        timeout: float = 15.0,
    ) -> None:
        if not token or not guild_id:
            raise ValueError("Discord token and guild id are required")
        self._token = token
        self._guild_id = guild_id
        self._opener = opener
        self._timeout = timeout

    def _call(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Any:
        request = urllib.request.Request(
            f"{DISCORD_API}{path}",
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers={
                "Authorization": f"Bot {self._token}",
                "Content-Type": "application/json",
                "User-Agent": "oci-hermes-registry (https://github.com, 1.0)",
            },
            method=method,
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                raw = response.read()
        except Exception as exc:
            # Never surface the response body or headers: they may echo the token.
            raise RuntimeError(f"Discord API {method} failed: {type(exc).__name__}") from None
        return json.loads(raw.decode("utf-8")) if raw else {}

    def create(self, name: str) -> str:
        created = self._call("POST", f"/guilds/{self._guild_id}/channels", {"name": name, "type": 0})
        channel_id = str(created.get("id", ""))
        if not channel_id.isdigit():
            raise RuntimeError("Discord API returned no channel id")
        logger.info("registry_discord_created route_channel=%s", channel_id)
        return channel_id

    def archive(self, channel_id: str) -> None:
        """Keep history: rename and deny @everyone from sending messages."""
        current = self._call("GET", f"/channels/{channel_id}")
        name = str(current.get("name") or channel_id)
        if not name.startswith("archive-"):
            self._call("PATCH", f"/channels/{channel_id}", {"name": f"archive-{name}"[:100]})
        self._call(
            "PUT",
            f"/channels/{channel_id}/permissions/{self._guild_id}",
            {"type": 0, "deny": str(_SEND_MESSAGES), "allow": "0"},
        )
        logger.info("registry_discord_archived channel=%s", channel_id)


def enqueue_request(
    plan: RegistryPlan,
    spool: Path | str,
    *,
    approval: Mapping[str, Any],
    binding: Mapping[str, Any] | None = None,
) -> Path:
    """Write an approved plan into the spool for the privileged applier.

    ``binding`` carries what the applier re-verifies: operation, candidate,
    plan_id, candidate_hash and the raw approval token.
    """
    spool = Path(spool)
    spool.mkdir(parents=True, exist_ok=True)
    name = f"req_{int(time.time()):010d}_{uuid.uuid4().hex[:12]}.json"
    payload = {
        "version": 1,
        "summary": plan.summary,
        "files": plan.files,
        "base_hashes": plan.base_hashes,
        "discord_actions": plan.discord_actions,
        "approval": dict(approval),
        **dict(binding or {}),
    }
    temporary = spool / f".{name}.tmp"
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, spool / name)
    return spool / name


def enqueue_restart_request(
    spool: Path | str,
    *,
    unit: str,
    approval: Mapping[str, Any],
    binding: Mapping[str, Any] | None = None,
) -> Path:
    """Queue an allowlisted systemd unit restart for the privileged applier."""
    if unit not in ALLOWED_RESTART_UNITS:
        raise ValueError(f"restart unit is not allowlisted: {unit}")
    spool = Path(spool)
    spool.mkdir(parents=True, exist_ok=True)
    name = f"req_{int(time.time()):010d}_{uuid.uuid4().hex[:12]}.json"
    payload = {
        "version": 1,
        "kind": "restart",
        "unit": unit,
        "summary": f"restart {unit}",
        "files": {},
        "base_hashes": {},
        "discord_actions": [],
        "approval": dict(approval),
        **dict(binding or {}),
    }
    temporary = spool / f".{name}.tmp"
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, spool / name)
    return spool / name


def verify_restart_request(payload: Mapping[str, Any], *, approval: Any) -> None:
    """Check that ``payload`` is an approved gateway restart_service plan."""
    from runtime.approval_token import ApprovalValidationError
    from runtime.control_plane import candidate_digest

    if payload.get("kind") != "restart":
        raise RequestRejected("request is not a restart")
    unit = payload.get("unit")
    if unit not in ALLOWED_RESTART_UNITS:
        raise RequestRejected("restart unit is not allowlisted")
    operation = payload.get("operation")
    candidate = payload.get("candidate")
    if operation != "gateway" or not isinstance(candidate, Mapping):
        raise RequestRejected("restart request does not name a gateway operation")
    if str(candidate.get("action") or "").strip().lower() != "restart_service":
        raise RequestRejected("restart request action is not restart_service")
    if candidate.get("unit") != unit:
        raise RequestRejected("restart unit does not match the approved candidate")
    try:
        digest = candidate_digest(operation, candidate)
    except Exception:
        raise RequestRejected("candidate is not a valid control-plane candidate") from None
    if payload.get("candidate_hash") != f"sha256:{digest}" or payload.get("plan_id") != f"plan_{digest[:32]}":
        raise RequestRejected("candidate does not match the approved plan")
    try:
        approval.validate_and_consume(
            plan_id=payload["plan_id"],
            plan_hash=payload["candidate_hash"],
            approval_id=payload.get("approval_token"),
        )
    except ApprovalValidationError as exc:
        raise RequestRejected(f"approval rejected: {exc}") from None


def apply_restart_request(
    request: Path | str,
    *,
    verify: Callable[[Mapping[str, Any]], None],
    restart_cmd: Callable[[str], None] | None = None,
    is_active: Callable[[str], str] | None = None,
    gateway_status: Callable[[], str] | None = None,
    ready_timeout: float = 90.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Restart an allowlisted unit and record the post-status result.

    The unit is Type=simple, so systemd reports it active before Hermes has
    loaded; readiness is polled until ``ready_timeout`` before failing.
    """
    request = Path(request)
    finished = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        payload = json.loads(request.read_text(encoding="utf-8"))
    except Exception as exc:
        return _write_result(
            request,
            {
                "request_id": request.stem,
                "status": "rejected",
                "reason": f"invalid request: {type(exc).__name__}",
                "finished_at": finished,
                "post_status": {},
            },
        )
    if payload.get("kind") != "restart":
        return _write_result(
            request,
            {
                "request_id": request.stem,
                "status": "rejected",
                "reason": "not a restart request",
                "finished_at": finished,
                "post_status": {},
            },
        )
    unit = str(payload.get("unit") or "")
    if unit not in ALLOWED_RESTART_UNITS:
        return _write_result(
            request,
            {
                "request_id": request.stem,
                "status": "rejected",
                "reason": "restart unit is not allowlisted",
                "finished_at": finished,
                "post_status": {},
            },
        )
    try:
        verify(payload)
    except RequestRejected as exc:
        return _write_result(
            request,
            {
                "request_id": request.stem,
                "status": "rejected",
                "reason": str(exc),
                "finished_at": finished,
                "post_status": {},
            },
        )

    def _restart(target: str) -> None:
        subprocess.run(["systemctl", "restart", target], check=True, timeout=120)

    def _active(target: str) -> str:
        completed = subprocess.run(
            ["systemctl", "is-active", target],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return (completed.stdout or completed.stderr or "").strip() or str(completed.returncode)

    def _gateway() -> str:
        hermes_bin = str(os.environ.get("HERMES_BIN", "hermes")).strip() or "hermes"
        completed = subprocess.run(
            [hermes_bin, "gateway", "status"],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return (completed.stdout or completed.stderr or "").strip()

    restart_fn = restart_cmd or _restart
    active_fn = is_active or _active
    status_fn = gateway_status or _gateway
    post_status: dict[str, Any] = {}
    def _ready() -> tuple[str, str]:
        post_status["unit_active"] = active_fn(unit)
        post_status["gateway_status"] = status_fn()
        unit_state = str(post_status["unit_active"] or "").strip().lower()
        gateway_state = str(post_status["gateway_status"] or "").strip().lower()
        return unit_state, gateway_state

    def _healthy(unit_state: str, gateway_state: str) -> bool:
        return (
            unit_state == "active"
            and "gateway is running" in gateway_state
            and "gateway is not running" not in gateway_state
        )

    try:
        restart_fn(unit)
        deadline = clock() + ready_timeout
        unit_active, gateway_text = _ready()
        while not _healthy(unit_active, gateway_text) and clock() < deadline:
            sleep(2.0)
            unit_active, gateway_text = _ready()
    except Exception as exc:
        return _write_result(
            request,
            {
                "request_id": request.stem,
                "status": "failed",
                "reason": f"restart: {type(exc).__name__}",
                "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "post_status": post_status,
            },
        )
    if unit_active != "active":
        return _write_result(
            request,
            {
                "request_id": request.stem,
                "status": "failed",
                "reason": "unit not active after restart",
                "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "post_status": post_status,
            },
        )
    if "gateway is not running" in gateway_text or "gateway is running" not in gateway_text:
        return _write_result(
            request,
            {
                "request_id": request.stem,
                "status": "failed",
                "reason": "gateway not running after restart",
                "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "post_status": post_status,
            },
        )
    return _write_result(
        request,
        {
            "request_id": request.stem,
            "status": "applied",
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "post_status": post_status,
        },
    )


def _write_result(request: Path, result: dict[str, Any]) -> dict[str, Any]:
    request.with_suffix(".result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    logger.info("registry_request status=%s request=%s", result["status"], request.name)
    return result


MANAGED_MANIFEST = ".registry-managed"


def _record_managed(root: Path, relatives: list[str]) -> None:
    """Remember registry-written files so install.sh does not overwrite them."""
    manifest = root / MANAGED_MANIFEST
    current = set(manifest.read_text(encoding="utf-8").split()) if manifest.is_file() else set()
    lines = sorted(current | set(relatives))
    _atomic_write(manifest, "".join(f"{line}\n" for line in lines))


def _atomic_write(path: Path, content: str, *, preserve_metadata: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata = path.stat() if preserve_metadata else None
    temporary = path.with_name(f".{path.name}.registry-tmp")
    temporary.write_text(content, encoding="utf-8")
    if metadata is not None:
        owner = (metadata.st_uid, metadata.st_gid)
        temporary_metadata = temporary.stat()
        if (temporary_metadata.st_uid, temporary_metadata.st_gid) != owner:
            os.chown(temporary, *owner)
        temporary.chmod(stat.S_IMODE(metadata.st_mode))
    os.replace(temporary, path)


def refresh_managed_profile_metadata(root: Path, release_profiles: Path) -> None:
    manifest = root / MANAGED_MANIFEST
    if not manifest.is_file():
        return
    managed_profiles = {PROFILES, POLICY_PROFILES}.intersection(
        manifest.read_text(encoding="utf-8").split()
    )
    if not managed_profiles:
        return
    lock = yaml.safe_load((root / "versions.lock.yml").read_text(encoding="utf-8"))
    pin = {key: lock["hermes"][key] for key in ("version", "release", "commit")}
    for relative in sorted(managed_profiles):
        path = root / relative
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        updated_pin = {**document["hermes"], **pin}
        changed = document["hermes"] != updated_pin
        document["hermes"] = updated_pin
        if relative == PROFILES:
            release = yaml.safe_load(release_profiles.read_text(encoding="utf-8"))
            allowed = release["profile_defaults"]["allowed_model_providers"]
            defaults = document["profile_defaults"]
            if defaults.get("allowed_model_providers") != allowed:
                defaults["allowed_model_providers"] = allowed
                changed = True
            for profile in document["profiles"].values():
                if "allowed_model_providers" in profile and profile["allowed_model_providers"] != allowed:
                    profile["allowed_model_providers"] = allowed
                    changed = True
        if changed:
            _atomic_write(
                path,
                yaml.safe_dump(document, sort_keys=False, allow_unicode=True),
                preserve_metadata=True,
            )
        # The gateway must be able to read registries left root-only by an earlier refresh.
        if stat.S_IMODE(path.stat().st_mode) == 0o600:
            path.chmod(0o644)


def apply_request(
    request: Path | str,
    *,
    root: Path | str,
    discord: DiscordChannels,
    regenerate: Callable[[], None],
    restart: Callable[[], None],
    verify: Callable[[Mapping[str, Any]], None],
) -> dict[str, Any]:
    request = Path(request)
    root = Path(root)
    try:
        payload = json.loads(request.read_text(encoding="utf-8"))
        files: dict[str, str] = dict(payload["files"])
        base_hashes: dict[str, str] = dict(payload["base_hashes"])
        actions: list[dict[str, str]] = list(payload.get("discord_actions") or [])
    except Exception as exc:
        return _write_result(request, {"status": "rejected", "reason": f"invalid request: {type(exc).__name__}"})

    for relative in files:
        target = (root / relative).resolve()
        if root.resolve() not in target.parents:
            return _write_result(request, {"status": "rejected", "reason": f"path escapes root: {relative}"})
    if set(base_hashes) != set(files):
        return _write_result(request, {"status": "rejected", "reason": "base hashes do not cover the files"})
    for relative, expected in base_hashes.items():
        if file_hash(root / relative) != expected:
            return _write_result(request, {"status": "stale", "reason": f"{relative} changed after preview"})
    try:
        verify(payload)
    except RequestRejected as exc:
        return _write_result(request, {"status": "rejected", "reason": str(exc)})

    # Discord side effects first: a failure here leaves every file untouched.
    try:
        for action in actions:
            if action.get("op") == "create":
                channel_id = discord.create(action["name"])
                # Keep the id a YAML string whether or not the marker was quoted.
                marker = re.compile(r"(['\"]?)\$\{created:" + re.escape(action["route"]) + r"\}\1")
                files = {name: marker.sub(f"'{channel_id}'", content) for name, content in files.items()}
            elif action.get("op") == "archive":
                discord.archive(action["channel_id"])
            else:
                raise ValueError("unknown discord action")
    except Exception as exc:
        return _write_result(request, {"status": "failed", "reason": f"discord: {type(exc).__name__}"})
    if any(_PENDING_RE.search(content) for content in files.values()):
        return _write_result(request, {"status": "rejected", "reason": "unresolved channel placeholder"})

    originals = {
        relative: (root / relative).read_text(encoding="utf-8") if (root / relative).is_file() else None
        for relative in files
    }

    def rollback() -> None:
        for relative, content in originals.items():
            path = root / relative
            if content is None:
                path.unlink(missing_ok=True)
            else:
                _atomic_write(path, content)

    for relative, content in files.items():
        _atomic_write(root / relative, content)
    errors = validate_root(root)
    if errors:
        rollback()
        return _write_result(request, {"status": "rolled_back", "reason": "validation failed", "errors": errors[:10]})
    try:
        regenerate()
    except Exception as exc:
        rollback()
        return _write_result(request, {"status": "rolled_back", "reason": f"regenerate: {type(exc).__name__}"})
    _record_managed(root, list(files))
    try:
        restart()
    except Exception as exc:
        return _write_result(request, {"status": "applied", "restart": f"failed: {type(exc).__name__}"})
    return _write_result(request, {"status": "applied", "summary": payload.get("summary", "")})


def process_spool(
    spool: Path,
    *,
    root: Path,
    discord: DiscordChannels,
    regenerate: Callable[[], None],
    restart: Callable[[], None],
    verify: Callable[[Mapping[str, Any]], None],
    verify_restart: Callable[[Mapping[str, Any]], None],
    restart_cmd: Callable[[str], None] | None = None,
    is_active: Callable[[str], str] | None = None,
    gateway_status: Callable[[], str] | None = None,
) -> list[dict[str, Any]]:
    results = []
    for request in sorted(spool.glob("req_*.json")):
        if not _REQUEST_NAME_RE.fullmatch(request.name) or request.with_suffix(".result.json").exists():
            continue
        try:
            payload = json.loads(request.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
        if payload.get("kind") == "restart":
            results.append(
                apply_restart_request(
                    request,
                    verify=verify_restart,
                    restart_cmd=restart_cmd,
                    is_active=is_active,
                    gateway_status=gateway_status,
                )
            )
        else:
            results.append(
                apply_request(
                    request, root=root, discord=discord, regenerate=regenerate, restart=restart, verify=verify
                )
            )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spool", type=Path, default=DEFAULT_SPOOL)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--hermes-home", default=os.environ.get("HERMES_HOME", "/var/lib/hermes"))
    parser.add_argument("--gateway-unit", default="hermes-secretary-minimal.service")
    parser.add_argument("--gateway-user", default="hermes")
    parser.add_argument("--nonce-db", type=Path, default=DEFAULT_NONCE_DB)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)

    discord = DiscordChannelClient(
        token=os.environ.get("DISCORD_BOT_TOKEN", ""),
        guild_id=os.environ.get("DISCORD_GUILD_ID", ""),
    )

    def regenerate() -> None:
        # HERMES_HOME is writable by the gateway user, so write it with that
        # user's privileges: as root, a planted symlink would redirect the write.
        subprocess.run(
            [sys.executable, "-m", "runtime.config", "--output", args.hermes_home],
            cwd=args.root,
            check=True,
            timeout=300,
            user=args.gateway_user,
            group=args.gateway_user,
            extra_groups=[],
        )

    def restart() -> None:
        subprocess.run(["systemctl", "restart", args.gateway_unit], check=True, timeout=120)

    from runtime.approval_token import ApprovalService

    approval = ApprovalService(db_path=args.nonce_db)

    def verify(payload: Mapping[str, Any]) -> None:
        verify_request(payload, root=args.root, approval=approval)

    def verify_restart(payload: Mapping[str, Any]) -> None:
        verify_restart_request(payload, approval=approval)

    results = process_spool(
        args.spool,
        root=args.root,
        discord=discord,
        regenerate=regenerate,
        restart=restart,
        verify=verify,
        verify_restart=verify_restart,
    )
    return 0 if all(result["status"] == "applied" for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
