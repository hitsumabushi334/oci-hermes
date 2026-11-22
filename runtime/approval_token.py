from __future__ import annotations

"""Signed, one-time approval tokens for control-plane apply.

This is a local HMAC validation boundary, not a production multi-eye approval
service.  When ``CONTROL_PLANE_APPROVAL_SECRET`` is not configured, ``apply``
fails closed with ``approval_service_unconfigured``.  Production deployments
should replace this with an external approval service that returns signed
tokens after human review.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any


class ApprovalValidationError(ValueError):
    """The approval token is invalid, expired, reused, or the service is unconfigured."""


class ApprovalService:
    """Issue and validate HMAC-SHA256 approval tokens bound to a plan."""

    def __init__(
        self,
        secret: bytes | None = None,
        *,
        db_path: Path | str | None = None,
    ) -> None:
        if secret is None:
            secret = _load_secret_from_environment()
        self._secret = secret
        self._db_path = _durable_nonce_db_path(db_path)
        if (
            self._secret is not None
            and len(self._secret) >= 32
            and self._db_path is None
        ):
            raise ApprovalValidationError(
                "approval service requires durable nonce storage"
            )

    def is_configured(self) -> bool:
        return (
            self._secret is not None
            and len(self._secret) >= 32
            and self._db_path is not None
        )

    def issue(
        self,
        plan_id: str,
        plan_hash: str,
        approver: str,
        ttl_seconds: int = 300,
    ) -> str:
        """Return a signed approval token for the given plan."""
        if not self.is_configured():
            raise ApprovalValidationError("approval service is not configured")
        if not isinstance(plan_id, str) or not plan_id:
            raise ApprovalValidationError("plan_id is required")
        if not isinstance(plan_hash, str) or not plan_hash:
            raise ApprovalValidationError("plan_hash is required")
        issued_at = int(time.time())
        expires_at = issued_at + ttl_seconds
        nonce = secrets.token_urlsafe(16)
        payload = {
            "plan_id": plan_id,
            "plan_hash": plan_hash,
            "approver": str(approver),
            "issued_at": issued_at,
            "expires_at": expires_at,
            "nonce": nonce,
        }
        token_payload = {**payload, "signature": _sign(payload, self._secret)}
        encoded = (
            base64.urlsafe_b64encode(
                json.dumps(
                    token_payload,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            )
            .decode("ascii")
            .rstrip("=")
        )
        return f"oci-approve:{encoded}"

    def validate_and_consume(
        self,
        plan_id: str,
        plan_hash: str,
        approval_id: str,
        *,
        current_time: int | None = None,
    ) -> dict[str, Any]:
        """Validate token binding, signature, expiry, and single use, then consume it."""
        if self._secret is None or len(self._secret) < 32:
            raise ApprovalValidationError(
                "approval service secret is not configured; apply is staging-only"
            )
        if self._db_path is None:
            raise ApprovalValidationError(
                "approval service requires durable nonce storage"
            )
        if not isinstance(approval_id, str) or not approval_id.startswith("oci-approve:"):
            raise ApprovalValidationError("approval_id format is invalid")
        encoded = approval_id[len("oci-approve:") :]
        padded = encoded + "=" * (-len(encoded) % 4)
        try:
            token_payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        except Exception as exc:
            raise ApprovalValidationError("approval_id is malformed") from exc

        if not isinstance(token_payload, Mapping):
            raise ApprovalValidationError("approval_id payload is malformed")
        signature = token_payload.pop("signature", None)
        if not isinstance(signature, str):
            raise ApprovalValidationError("approval_id signature is missing")
        expected = _sign(token_payload, self._secret)
        if not hmac.compare_digest(expected, signature):
            raise ApprovalValidationError("approval_id signature is invalid")

        if token_payload.get("plan_id") != plan_id:
            raise ApprovalValidationError("approval_id is bound to a different plan")
        if token_payload.get("plan_hash") != plan_hash:
            raise ApprovalValidationError("approval_id candidate hash mismatch")

        now = current_time if current_time is not None else int(time.time())
        expires_at = token_payload.get("expires_at")
        if not isinstance(expires_at, int) or expires_at < now:
            raise ApprovalValidationError("approval_id has expired")

        nonce = token_payload.get("nonce")
        if not isinstance(nonce, str) or not nonce:
            raise ApprovalValidationError("approval_id nonce is missing")
        self._consume(nonce)

        return {
            "approver": token_payload.get("approver", "unknown"),
            "issued_at": token_payload.get("issued_at"),
            "expires_at": expires_at,
            "nonce": nonce,
        }

    def _consume(self, nonce: str) -> None:
        if self._db_path is None:
            raise ApprovalValidationError(
                "approval service requires durable nonce storage"
            )
        path = Path(self._db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS consumed_approvals (
                    nonce TEXT PRIMARY KEY,
                    consumed_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
                """
            )
            try:
                conn.execute(
                    "INSERT INTO consumed_approvals (nonce) VALUES (?)",
                    (nonce,),
                )
            except sqlite3.IntegrityError as exc:
                raise ApprovalValidationError("approval_id has already been used") from exc


def _durable_nonce_db_path(db_path: Path | str | None) -> Path | None:
    if db_path is None:
        return None
    text = str(db_path).strip()
    lowered = text.casefold()
    if not text or lowered == ":memory:" or lowered.startswith("file:"):
        raise ApprovalValidationError(
            "approval service requires durable nonce storage"
        )
    return Path(text)


def _load_secret_from_environment() -> bytes | None:
    file_path = os.getenv("CONTROL_PLANE_APPROVAL_SECRET_FILE", "").strip()
    if file_path:
        raw = Path(file_path).read_bytes()
        return base64.b64decode(raw)
    env_value = os.getenv("CONTROL_PLANE_APPROVAL_SECRET", "").strip()
    if env_value:
        return base64.b64decode(env_value)
    return None


def _sign(payload: dict[str, Any], secret: bytes) -> str:
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hmac.new(secret, canonical, hashlib.sha256).hexdigest()
