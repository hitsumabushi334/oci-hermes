from __future__ import annotations

"""Authorized artifact-backed handoff for Hermes's native Discord media path.

Outbound Discord images must be registered in ``ARTIFACT_ROOT`` (via the
``secretary_artifacts`` plugin) and pass path, symlink, extension, MIME,
magic-byte, and size checks before they are emitted as Hermes ``MEDIA:<path>``
directives.  Raw ``MEDIA:`` directives in untrusted model output are stripped
so arbitrary host files or remote URLs cannot be uploaded.
"""

import csv
import hashlib
import os
import re
import sqlite3
import stat
from collections.abc import Mapping, Sequence
from contextlib import ExitStack, closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

from runtime.artifact_validation import (
    DOCUMENT_MIME_TYPES,
    validate_artifact_filename,
    validate_document,
)

ALLOWED_IMAGE_MIME_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
ALLOWED_IMAGE_EXTENSIONS: frozenset[str] = frozenset(ALLOWED_IMAGE_MIME_TYPES)
ALLOWED_DOCUMENT_MIME_TYPES = DOCUMENT_MIME_TYPES
ALLOWED_ATTACHMENT_MIME_TYPES = {**ALLOWED_IMAGE_MIME_TYPES, **ALLOWED_DOCUMENT_MIME_TYPES}

DEFAULT_MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MiB (Discord standard attachment ceiling)
DEFAULT_MAX_TOTAL_ATTACHMENT_BYTES = 20 * 1024 * 1024
HARD_MAX_IMAGE_BYTES = 25 * 1024 * 1024
DEFAULT_MAX_IMAGES_PER_MESSAGE = 4
HARD_MAX_IMAGES_PER_MESSAGE = 10

ARTIFACT_URI_PREFIX = "artifact-store://"
ARTIFACT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

# Mask protected markdown spans (length-preserving) so code examples / quotes
# never trigger live attachment uploads or get rewritten.  Inline code spans
# carrying a MEDIA: directive (e.g. `` `MEDIA:/path` `` or ``MEDIA:`/path` ``)
# are intentionally left unmasked because Hermes's native media extractor
# executes them.
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_BLOCKQUOTE_RE = re.compile(r"^>.*$", re.MULTILINE)
_MEDIA_PREFIX_BEFORE_CODE_RE = re.compile(r"MEDIA:[ \t]*$", re.IGNORECASE)

# Authorized directives:
#   ARTIFACT_MEDIA:<artifact_id>
#   ARTIFACT_MEDIA:artifact-store://<artifact_id>
#   MEDIA:artifact-store://<artifact_id>
_ARTIFACT_DIRECTIVE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:ARTIFACT_MEDIA:[ \t]*(?:artifact-store://)?|MEDIA:[ \t]*artifact-store://)"
    r"(?P<ref>\"[^\"\n\x00]+\"|'[^'\n\x00]+'|"
    r"[^\s\x00,;)\]}>、。」』）】》〉]+?(?=[.。!?！？、,;)\]}>」』）】》〉]*(?:\s|\x00|$)))",
    re.IGNORECASE,
)

# Any remaining raw MEDIA:<...> directive (local paths, URLs, backtick-wrapped
# inline code directives, etc.) that must be stripped before reaching Hermes's
# native media extractor.  Bare prose uses uppercase ``MEDIA:`` (matching
# Hermes's ``"MEDIA:" in text`` gate) so ordinary text like "Social media:
# Instagram" is never altered, while inline-code spans stay case-insensitive to
# match Hermes's ``inner.upper().startswith("MEDIA:")`` handling.
_RAW_MEDIA_DIRECTIVE_RE = re.compile(
    r"`[ \t]*(?i:MEDIA):[ \t]*[^`\n\x00]+`"
    r"|(?<![A-Za-z0-9_])MEDIA:[ \t]*(?:\"[^\"\n\x00]+\"|'[^'\n\x00]+'|`[^`\n\x00]+`|[^\s\x00,;)\]}>]+)"
)

_DELIVERY_FLAG_RE = re.compile(r"\[\[(?:as_document|audio_as_voice)\]\]")


class ArtifactAuthorizationError(ValueError):
    """Raised when an outbound artifact fails policy or integrity checks."""

    def __init__(self, reason: str, detail: str | None = None) -> None:
        self.reason = reason
        super().__init__(detail or reason)


@dataclass(frozen=True)
class AuthorizedDiscordImage:
    """A validated, registered image file under ``ARTIFACT_ROOT``."""

    artifact_id: str
    path: Path
    relative_path: str
    mime_type: str
    size_bytes: int
    sha256: str

    def format_native_media_directive(self) -> str:
        """Format as a Hermes ``MEDIA:<path>`` directive for native upload."""
        raw = str(self.path)
        if any(char.isspace() for char in raw):
            return f'MEDIA:"{raw}"'
        return f"MEDIA:{raw}"


@dataclass(frozen=True)
class AuthorizedDiscordDocument(AuthorizedDiscordImage):
    """A validated, registered document for native Discord upload."""


@dataclass(frozen=True)
class RejectedArtifact:
    """Safe audit record for a rejected outbound image reference."""

    reference: str
    reason: str


@dataclass(frozen=True)
class PreparedDiscordOutbound:
    """Sanitized text plus validated attachments ready for Discord delivery."""

    text: str
    images: tuple[AuthorizedDiscordImage, ...]
    rejected: tuple[RejectedArtifact, ...] = ()
    stripped_raw_media_count: int = 0
    attachments: tuple[AuthorizedDiscordImage, ...] = ()

    def __post_init__(self) -> None:
        if not self.attachments and self.images:
            object.__setattr__(self, "attachments", self.images)

    @property
    def has_deliverable(self) -> bool:
        return bool(self.text.strip() or self.attachments)

    def render_for_gateway(self) -> str:
        """Render cleaned text with native ``MEDIA:<path>`` directives for Hermes gateway."""
        directives = [attachment.format_native_media_directive() for attachment in self.attachments]
        body = self.text.strip()
        if body and directives:
            return body + "\n" + "\n".join(directives)
        if directives:
            return "\n".join(directives)
        return self.text


def detect_image_mime(header: bytes) -> str | None:
    """Identify supported Discord image formats from leading magic bytes."""
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    return None


def _is_env_basename(name: str) -> bool:
    folded = name.lower()
    return folded == ".env" or folded.startswith(".env.") or folded == ".envrc"


def _configured_max_image_bytes(explicit: int | None = None) -> int:
    if explicit is not None:
        if explicit <= 0 or explicit > HARD_MAX_IMAGE_BYTES:
            raise ValueError("max_bytes must be between 1 and 25 MiB")
        return int(explicit)
    raw = os.getenv("DISCORD_MAX_IMAGE_BYTES", "").strip()
    if not raw:
        return DEFAULT_MAX_IMAGE_BYTES
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_MAX_IMAGE_BYTES
    return max(1, min(parsed, HARD_MAX_IMAGE_BYTES))


def _configured_max_images(explicit: int | None = None) -> int:
    if explicit is not None:
        if explicit <= 0 or explicit > HARD_MAX_IMAGES_PER_MESSAGE:
            raise ValueError("max_images must be between 1 and 10")
        return int(explicit)
    raw = os.getenv("DISCORD_MAX_IMAGES_PER_MESSAGE", "").strip()
    if not raw:
        return DEFAULT_MAX_IMAGES_PER_MESSAGE
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_MAX_IMAGES_PER_MESSAGE
    return max(1, min(parsed, HARD_MAX_IMAGES_PER_MESSAGE))


def _resolve_artifact_root(explicit: str | Path | None = None) -> Path:
    raw = str(explicit).strip() if explicit is not None else os.getenv("ARTIFACT_ROOT", "").strip()
    if not raw:
        raise ArtifactAuthorizationError("artifact_root_unconfigured")
    if "\x00" in raw:
        raise ArtifactAuthorizationError("artifact_root_invalid")
    root = Path(raw)
    if not root.exists() or not root.is_dir():
        raise ArtifactAuthorizationError("artifact_root_unavailable")
    return root.resolve()


def _resolve_registry_db(root: Path, explicit: str | Path | None = None) -> Path:
    if explicit is not None:
        raw = str(explicit).strip()
    else:
        raw = os.getenv("ARTIFACT_REGISTRY_DB", "").strip()
    if raw:
        if "\x00" in raw:
            raise ArtifactAuthorizationError("registry_db_invalid")
        return Path(os.path.expandvars(raw)).resolve()
    return (root / "registry.db").resolve()


def _normalize_artifact_id(reference: str) -> str:
    if not isinstance(reference, str):
        raise ArtifactAuthorizationError("invalid_reference")
    value = reference.strip().strip("\"'`")
    if not value or "\x00" in value:
        raise ArtifactAuthorizationError("invalid_reference")
    if value.lower().startswith(ARTIFACT_URI_PREFIX):
        value = value[len(ARTIFACT_URI_PREFIX) :]
    if not ARTIFACT_ID_RE.fullmatch(value):
        raise ArtifactAuthorizationError("invalid_artifact_id")
    return value


def _lookup_attachment_record(db_path: Path, artifact_id: str) -> sqlite3.Row:
    if not db_path.is_file():
        raise ArtifactAuthorizationError("artifact_not_registered")
    try:
        with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM artifact_registry WHERE artifact_id = ?", (artifact_id,),
            ).fetchone()
    except sqlite3.Error as exc:
        raise ArtifactAuthorizationError("registry_unavailable") from exc
    if row is None:
        raise ArtifactAuthorizationError("artifact_not_registered")
    return row


def _resolve_bounded_file(root: Path, relative_path: str) -> tuple[Path, str]:
    value = relative_path.strip()
    if not value or "\x00" in value:
        raise ArtifactAuthorizationError("invalid_artifact_path")
    windows = PureWindowsPath(value)
    posix = PurePosixPath(value.replace("\\", "/"))
    if windows.is_absolute() or windows.drive or posix.is_absolute():
        raise ArtifactAuthorizationError("path_outside_artifact_root")
    if any(part in ("..", "") for part in posix.parts):
        raise ArtifactAuthorizationError("path_outside_artifact_root")

    # Reject symlinks at any segment inside ARTIFACT_ROOT.
    current = root
    for part in posix.parts:
        current = current / part
        if current.is_symlink():
            raise ArtifactAuthorizationError("symlink_not_allowed")

    try:
        resolved = current.resolve(strict=True)
    except OSError as exc:
        raise ArtifactAuthorizationError("artifact_missing") from exc

    try:
        canonical_relative = resolved.relative_to(root).as_posix()
    except ValueError as exc:
        raise ArtifactAuthorizationError("path_outside_artifact_root") from exc

    if not resolved.is_file():
        raise ArtifactAuthorizationError("artifact_not_a_file")
    if _is_env_basename(resolved.name):
        raise ArtifactAuthorizationError("env_file_not_allowed")
    raw_resolved = str(resolved)
    if any(char in raw_resolved for char in ("\n", "\r", "\x00", '"')):
        raise ArtifactAuthorizationError("unsafe_artifact_path")
    return resolved, canonical_relative


def _normalize_mime(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.split(";", 1)[0].strip().lower()
    if normalized == "image/jpg":
        return "image/jpeg"
    return normalized or None


def resolve_authorized_image(
    reference: str,
    *,
    artifact_root: str | Path | None = None,
    registry_db: str | Path | None = None,
    max_bytes: int | None = None,
) -> AuthorizedDiscordImage:
    """Validate and resolve a registered image artifact under ``ARTIFACT_ROOT``."""
    artifact_id = _normalize_artifact_id(reference)
    root = _resolve_artifact_root(artifact_root)
    db_path = _resolve_registry_db(root, registry_db)
    record = dict(_lookup_attachment_record(db_path, artifact_id))
    relative_path, registered_mime = str(record["relative_path"]), record.get("mime_type")
    resolved, canonical_relative = _resolve_bounded_file(root, relative_path)
    if record.get("owner_profile") == "general" or canonical_relative.split("/", 1)[0] == "general":
        raise ArtifactAuthorizationError("artifact_owner_context_required")

    suffix = resolved.suffix.lower()
    expected_mime = ALLOWED_IMAGE_MIME_TYPES.get(suffix)
    if expected_mime is None:
        raise ArtifactAuthorizationError("unsupported_image_extension")

    limit = _configured_max_image_bytes(max_bytes)
    try:
        stat = resolved.stat()
    except OSError as exc:
        raise ArtifactAuthorizationError("artifact_unreadable") from exc
    if stat.st_size <= 0:
        raise ArtifactAuthorizationError("artifact_empty")
    if stat.st_size > limit:
        raise ArtifactAuthorizationError("artifact_too_large")

    digest = hashlib.sha256()
    header = b""
    total = 0
    try:
        with resolved.open("rb") as handle:
            while chunk := handle.read(65536):
                if len(header) < 16:
                    header += chunk[: 16 - len(header)]
                total += len(chunk)
                if total > limit:
                    raise ArtifactAuthorizationError("artifact_too_large")
                digest.update(chunk)
    except ArtifactAuthorizationError:
        raise
    except OSError as exc:
        raise ArtifactAuthorizationError("artifact_unreadable") from exc

    if total <= 0:
        raise ArtifactAuthorizationError("artifact_empty")

    detected_mime = detect_image_mime(header)
    if detected_mime != expected_mime:
        raise ArtifactAuthorizationError("image_signature_mismatch")

    normalized_registered = _normalize_mime(registered_mime)
    if normalized_registered is not None and normalized_registered != expected_mime:
        raise ArtifactAuthorizationError("mime_type_mismatch")

    return AuthorizedDiscordImage(
        artifact_id=artifact_id,
        path=resolved,
        relative_path=canonical_relative,
        mime_type=expected_mime,
        size_bytes=total,
        sha256=digest.hexdigest(),
    )


def _read_attachment(path: Path, root: Path, limit: int) -> bytes:
    try:
        with ExitStack() as stack:
            directory = None
            if os.name == "nt":
                if any(part.is_symlink() for part in (path, *path.parents)) or path.resolve(strict=True) != path:
                    raise ArtifactAuthorizationError("symlink_not_allowed")
                path.relative_to(root)
                file = stack.enter_context(path.open("rb"))
            else:
                flags = os.O_RDONLY | os.O_NOFOLLOW
                directory = os.open(path.anchor, flags | os.O_DIRECTORY)
                stack.callback(os.close, directory)
                for component in path.parts[1:-1]:
                    directory = os.open(component, flags | os.O_DIRECTORY, dir_fd=directory)
                    stack.callback(os.close, directory)
                fd = os.open(path.name, flags | os.O_NONBLOCK, dir_fd=directory)
                file = stack.enter_context(os.fdopen(fd, "rb"))
            before = os.fstat(file.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise ArtifactAuthorizationError("artifact_not_single_regular_file")
            if before.st_size > limit:
                raise ArtifactAuthorizationError("artifact_too_large")
            payload = file.read(limit + 1)
            after = os.fstat(file.fileno())
            current = (
                path.lstat() if directory is None
                else os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            )
            # Windows path stat reports creation time as ctime, unlike fstat.
            current_stamp, opened_stamp = (
                (current.st_birthtime_ns, after.st_birthtime_ns)
                if directory is None else (current.st_ctime_ns, after.st_ctime_ns)
            )
            if (
                len(payload) > limit or len(payload) != before.st_size
                or after.st_nlink != 1 or after.st_mtime_ns != before.st_mtime_ns
                or after.st_ctime_ns != before.st_ctime_ns
                or not stat.S_ISREG(current.st_mode) or current.st_nlink != 1
                or (current.st_dev, current.st_ino, current_stamp)
                != (after.st_dev, after.st_ino, opened_stamp)
            ):
                raise ArtifactAuthorizationError("artifact_integrity_mismatch")
            return payload
    except OSError as exc:
        raise ArtifactAuthorizationError("artifact_unreadable") from exc


def resolve_authorized_artifact(
    reference: str,
    *,
    artifact_root: str | Path | None = None,
    registry_db: str | Path | None = None,
    max_bytes: int | None = None,
    caller_profile: str | None = None,
    caller_user_id: str | None = None,
    caller_session_id: str | None = None,
) -> AuthorizedDiscordImage:
    """Resolve a registered image or document, enforcing General's owner boundary."""
    artifact_id = _normalize_artifact_id(reference)
    root = _resolve_artifact_root(artifact_root)
    supplied_root = artifact_root if artifact_root is not None else os.environ["ARTIFACT_ROOT"]
    if root != Path(os.path.abspath(str(supplied_root).strip())):
        raise ArtifactAuthorizationError("symlink_not_allowed")
    record = dict(_lookup_attachment_record(_resolve_registry_db(root, registry_db), artifact_id))
    relative_path = record.get("relative_path")
    if not isinstance(relative_path, str):
        raise ArtifactAuthorizationError("invalid_artifact_path")
    owner_profile = record.get("owner_profile")
    if (
        owner_profile == "general" or caller_profile == "general"
        or PurePosixPath(relative_path.strip().replace("\\", "/")).parts[:1] == ("general",)
    ):
        owner_user = record.get("owner_user_id")
        owner_session = record.get("owner_session_id")
        if (
            caller_profile != "general" or owner_profile != "general"
            or not isinstance(owner_user, str) or not owner_user.strip() or caller_user_id != owner_user
            or (owner_session not in (None, "") and caller_session_id != owner_session)
        ):
            raise ArtifactAuthorizationError("artifact_owner_mismatch")

    path, canonical_relative = _resolve_bounded_file(root, relative_path)
    if path != root.joinpath(*PurePosixPath(relative_path.strip().replace("\\", "/")).parts):
        raise ArtifactAuthorizationError("symlink_not_allowed")
    try:
        validate_artifact_filename(path.name)
    except (ValueError, UnicodeError) as exc:
        raise ArtifactAuthorizationError("unsafe_artifact_filename") from exc
    if record.get("filename") not in (None, path.name):
        raise ArtifactAuthorizationError("artifact_integrity_mismatch")
    mime = ALLOWED_ATTACHMENT_MIME_TYPES.get(path.suffix.lower())
    if mime is None:
        raise ArtifactAuthorizationError("unsupported_attachment_extension")
    payload = _read_attachment(path, root, min(_configured_max_image_bytes(max_bytes), DEFAULT_MAX_IMAGE_BYTES))
    checksum = hashlib.sha256(payload).hexdigest()
    if record.get("content_sha256") not in (None, checksum) or record.get("size_bytes") not in (None, len(payload)):
        raise ArtifactAuthorizationError("artifact_integrity_mismatch")
    registered_mime = record.get("mime_type")
    if registered_mime is not None and (
        not isinstance(registered_mime, str) or _normalize_mime(registered_mime) != mime
    ):
        raise ArtifactAuthorizationError("mime_type_mismatch")
    if path.suffix.lower() in ALLOWED_IMAGE_EXTENSIONS:
        if not payload:
            raise ArtifactAuthorizationError("artifact_empty")
        if detect_image_mime(payload[:16]) != mime:
            raise ArtifactAuthorizationError("image_signature_mismatch")
        return AuthorizedDiscordImage(artifact_id, path, canonical_relative, mime, len(payload), checksum)
    try:
        validate_document(payload, mime)
    except (ValueError, csv.Error, RecursionError) as exc:
        raise ArtifactAuthorizationError("artifact_document_invalid") from exc
    return AuthorizedDiscordDocument(artifact_id, path, canonical_relative, mime, len(payload), checksum)


def _blank_protected_spans(text: str) -> str:
    spans: list[tuple[int, int]] = [match.span() for match in _FENCED_CODE_RE.finditer(text)]
    for match in _INLINE_CODE_RE.finditer(text):
        start = match.start()
        if _MEDIA_PREFIX_BEFORE_CODE_RE.search(text[max(0, start - 20) : start]):
            continue
        inner = match.group(0)[1:-1].strip()
        if inner.upper().startswith("MEDIA:") and inner[6:].strip():
            continue
        spans.append(match.span())
    spans.extend(match.span() for match in _BLOCKQUOTE_RE.finditer(text))
    if not spans:
        return text
    chars = list(text)
    for start, end in spans:
        for index in range(start, end):
            if chars[index] != "\n":
                chars[index] = "\x00"
    return "".join(chars)


def _delete_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    parts: list[str] = []
    cursor = 0
    for start, end in merged:
        parts.append(text[cursor:start])
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def contains_media_directive(text: str) -> bool:
    """Fast check for whether text may contain any artifact or raw media directive."""
    if not text:
        return False
    upper = text.upper()
    return "ARTIFACT_MEDIA:" in upper or "MEDIA:" in upper or "[[AS_DOCUMENT]]" in upper or "[[AUDIO_AS_VOICE]]" in upper


def prepare_discord_outbound(
    text: str,
    *,
    extra_artifacts: Sequence[str | AuthorizedDiscordImage] = (),
    artifact_root: str | Path | None = None,
    registry_db: str | Path | None = None,
    max_bytes: int | None = None,
    max_images: int | None = None,
    allow_documents: bool = True,
    max_total_bytes: int | None = None,
    caller_profile: str | None = None,
    caller_user_id: str | None = None,
    caller_session_id: str | None = None,
) -> PreparedDiscordOutbound:
    """Extract authorized attachments and strip unauthorized ``MEDIA:`` directives.

    Ordinary text with no directives and no ``extra_artifacts`` is returned
    verbatim without whitespace normalization.
    """
    raw_text = text if isinstance(text, str) else ""
    has_directive = contains_media_directive(raw_text)
    if not has_directive and not extra_artifacts:
        return PreparedDiscordOutbound(text=raw_text, images=())

    candidate_refs: list[str | AuthorizedDiscordImage] = []
    removal_spans: list[tuple[int, int]] = []
    stripped_raw_count = 0

    if has_directive:
        masked = _blank_protected_spans(raw_text)
        authorized_spans: list[tuple[int, int]] = []
        for match in _ARTIFACT_DIRECTIVE_RE.finditer(masked):
            authorized_spans.append(match.span())
            removal_spans.append(match.span())
            raw_ref = raw_text[match.start("ref") : match.end("ref")]
            candidate_refs.append(raw_ref)

        for match in _RAW_MEDIA_DIRECTIVE_RE.finditer(masked):
            start, end = match.span()
            if any(a_start <= start < a_end for a_start, a_end in authorized_spans):
                continue
            removal_spans.append((start, end))
            stripped_raw_count += 1

        for match in _DELIVERY_FLAG_RE.finditer(masked):
            removal_spans.append(match.span())

    candidate_refs.extend(extra_artifacts)

    if removal_spans:
        cleaned = _delete_spans(raw_text, removal_spans)
        # Clean up empty lines left behind by removed directives without
        # altering ordinary prose lines.
        cleaned_lines = [line.rstrip() for line in cleaned.splitlines()]
        cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned_lines)).strip()
    else:
        cleaned = raw_text

    limit = _configured_max_images(max_images)
    total_limit = DEFAULT_MAX_TOTAL_ATTACHMENT_BYTES if max_total_bytes is None else max_total_bytes
    if not 0 < total_limit <= DEFAULT_MAX_TOTAL_ATTACHMENT_BYTES:
        raise ValueError("max_total_bytes must be between 1 and 20 MiB")
    total = 0
    images: list[AuthorizedDiscordImage] = []
    attachments: list[AuthorizedDiscordImage] = []
    seen_paths: set[Path] = set()
    rejected: list[RejectedArtifact] = []

    for item in candidate_refs:
        ref_label = item.artifact_id if isinstance(item, AuthorizedDiscordImage) else str(item).strip().strip("\"'`")
        try:
            attachment = resolve_authorized_artifact(
                ref_label, artifact_root=artifact_root, registry_db=registry_db, max_bytes=max_bytes,
                caller_profile=caller_profile, caller_user_id=caller_user_id, caller_session_id=caller_session_id,
            )
        except ArtifactAuthorizationError as exc:
            safe_label = ref_label if ARTIFACT_ID_RE.fullmatch(ref_label.removeprefix(ARTIFACT_URI_PREFIX)) else "<invalid>"
            rejected.append(RejectedArtifact(reference=safe_label, reason=exc.reason))
            continue
        is_document = isinstance(attachment, AuthorizedDiscordDocument)
        if is_document and not allow_documents:
            rejected.append(RejectedArtifact(attachment.artifact_id, "documents_not_allowed"))
            continue
        if attachment.path in seen_paths:
            continue
        if len(attachments) >= limit:
            rejected.append(RejectedArtifact(attachment.artifact_id, "image_limit_exceeded"))
            continue
        if total + attachment.size_bytes > total_limit:
            rejected.append(RejectedArtifact(attachment.artifact_id, "attachment_total_size_exceeded"))
            continue
        seen_paths.add(attachment.path)
        total += attachment.size_bytes
        attachments.append(attachment)
        if not is_document:
            images.append(attachment)

    return PreparedDiscordOutbound(
        text=cleaned,
        images=tuple(images),
        rejected=tuple(rejected),
        stripped_raw_media_count=stripped_raw_count,
        attachments=tuple(attachments),
    )


def native_media_send_env(
    base_env: Mapping[str, str] | None = None,
    *,
    artifact_root: str | Path | None = None,
) -> dict[str, str]:
    """Build subprocess environment for ``hermes send`` with strict native media policy."""
    env = dict(os.environ if base_env is None else base_env)
    env["HERMES_MEDIA_DELIVERY_STRICT"] = "1"
    raw_root = str(artifact_root).strip() if artifact_root is not None else env.get("ARTIFACT_ROOT", "").strip()
    if raw_root and "\x00" not in raw_root:
        root_path = Path(raw_root)
        if root_path.is_dir():
            resolved = str(root_path.resolve())
            existing = [
                entry.strip()
                for entry in env.get("HERMES_MEDIA_ALLOW_DIRS", "").split(os.pathsep)
                if entry.strip()
            ]
            if resolved not in existing:
                existing.append(resolved)
            env["HERMES_MEDIA_ALLOW_DIRS"] = os.pathsep.join(existing)
    return env
