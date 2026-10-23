from __future__ import annotations

"""Route general-gateway messages to policy-approved specialists via Jev.

Routing is sticky per Discord thread: the thread keeps its current agent until
Jev gives strong evidence for another one, and only a switch carries a bounded
handoff of the thread's recent turns.  Hermes sessions and Bot Chats stay the
canonical conversation state.

The sticky-routing metadata of a lane (current agent, turn counter, last switch
turn) is persisted to SQLite when ``SECRETARY_ROUTER_STATE_DB`` or
``HERMES_HOME`` is set, so a Gateway restart keeps each thread with its agent;
rows expire after ``state.ttl_seconds``.  Only metadata is stored: the
transcript buffer (Jev context and switch handoff) stays process-local and is
lost on restart.  Without a database path all state is process-local.
"""

import hashlib
import logging
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from router_layer import RoutingDecision, load_router_config
from runtime.router import RouterError, SpecialistMessenger, format_conversation_hint

logger = logging.getLogger("oci_hermes.router")

ROUTED_CLASSIFICATION = "CONFIDENTIAL"
DISCORD_CHUNK_CHARS = 1900
DISPATCH_WORKERS = 2
DISPATCH_MAX_PENDING = 8
MAX_TRACKED_THREADS = 512
MAX_PERSISTED_THREADS = 4096
STATE_PURGE_EVERY_WRITES = 100
STATE_SCHEMA_VERSION = 1
STATE_DB_ENV = "SECRETARY_ROUTER_STATE_DB"
DEFAULT_STATE_TTL_SECONDS = 604800

_DECIDER: Callable[..., RoutingDecision] | None = None
_DISPATCHER: Callable[[Any], None] | None = None
_JOB_RUNNER: Callable[[Any], None] | None = None
_STATE_LOCK = threading.Lock()
_PATH_FORBIDDEN = re.compile(r"(?:;|['\"]|--|/\*|\*/|\x00)")


def _validate_state_path(value: str | Path) -> Path:
    raw = str(value).strip()
    if not raw or raw == ":memory:" or _PATH_FORBIDDEN.search(raw):
        raise ValueError("router state path contains forbidden characters")
    if "://" in raw or raw.startswith("file:"):
        raise ValueError("router state URI paths are not allowed")
    path = Path(raw)
    if any(part == ".." for part in path.parts):
        raise ValueError("router state path traversal is not allowed")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


class RouterStateStore:
    """SQLite write-through store for per-lane sticky-routing metadata.

    Never stores message or transcript text.  A database that is not SQLite or
    carries an unknown schema version is renamed to ``<name>.corrupt-<ts>`` and
    replaced by an empty one.  Callers hold ``_STATE_LOCK``; the store's own
    lock only guards the shared connection.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        ttl_seconds: int = DEFAULT_STATE_TTL_SECONDS,
        max_rows: int = MAX_PERSISTED_THREADS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.path = _validate_state_path(path)
        self.ttl_seconds = int(ttl_seconds)
        self.max_rows = int(max_rows)
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._writes = 0
        try:
            self._connection = self._open()
        except sqlite3.DatabaseError as exc:
            logger.warning("router_state_db_quarantined error=%s", type(exc).__name__)
            self._quarantine()
            self._connection = self._open()
        self.purge()

    @classmethod
    def from_environment(cls) -> RouterStateStore | None:
        """The configured store, or ``None`` (process-local state) when unset or unusable."""
        raw = os.environ.get(STATE_DB_ENV, "").strip()
        if not raw:
            home = os.environ.get("HERMES_HOME", "").strip()
            if not home:
                return None
            raw = str(Path(home) / "secretary_router" / "state.db")
        try:
            ttl = load_router_config().state_ttl_seconds
        except (OSError, TypeError, ValueError) as exc:
            logger.warning("router_state_config_failed error=%s", type(exc).__name__)
            ttl = DEFAULT_STATE_TTL_SECONDS
        try:
            return cls(raw, ttl_seconds=ttl)
        except (sqlite3.Error, OSError, ValueError) as exc:
            logger.warning("router_state_db_unavailable error=%s", type(exc).__name__)
            return None

    def _open(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, check_same_thread=False, timeout=5)
        try:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                tables = connection.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'"
                ).fetchone()[0]
                if tables:
                    raise sqlite3.DatabaseError("unversioned router state database")
            elif version != STATE_SCHEMA_VERSION:
                raise sqlite3.DatabaseError(f"unknown router state schema version {version}")
            with connection:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS router_state ("
                    " platform TEXT NOT NULL,"
                    " chat_id TEXT NOT NULL,"
                    " lane TEXT NOT NULL,"
                    " current_target TEXT,"
                    " turn INTEGER NOT NULL,"
                    " last_switch_turn INTEGER,"
                    " updated_at REAL NOT NULL,"
                    " PRIMARY KEY (platform, chat_id, lane))"
                )
                connection.execute(f"PRAGMA user_version = {STATE_SCHEMA_VERSION}")
        except BaseException:
            connection.close()
            raise
        return connection

    def _quarantine(self) -> None:
        stamp = int(self._clock())
        target = self.path.with_name(f"{self.path.name}.corrupt-{stamp}")
        counter = 1
        while target.exists():
            target = self.path.with_name(f"{self.path.name}.corrupt-{stamp}-{counter}")
            counter += 1
        try:
            self.path.replace(target)
        except PermissionError:
            # Windows refuses to rename a file another handle holds open: keep a
            # copy as the quarantine and empty the original in place.
            shutil.copyfile(self.path, target)
            with self.path.open("r+b") as handle:
                handle.truncate(0)
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = self.path.with_name(self.path.name + suffix)
            if sidecar.exists():
                try:
                    sidecar.replace(target.with_name(target.name + suffix))
                except OSError as exc:
                    logger.warning("router_state_sidecar_quarantine_failed error=%s", type(exc).__name__)

    def load(self, key: tuple[str, str, str]) -> tuple[str | None, int, int | None] | None:
        """``(current_target, turn, last_switch_turn)`` of a lane, or ``None`` if absent or expired."""
        cutoff = self._clock() - self.ttl_seconds
        with self._lock:
            row = self._connection.execute(
                "SELECT current_target, turn, last_switch_turn FROM router_state"
                " WHERE platform = ? AND chat_id = ? AND lane = ? AND updated_at >= ?",
                (*key, cutoff),
            ).fetchone()
        if row is None:
            return None
        current, turn, last_switch = row
        if (
            not (current is None or isinstance(current, str))
            or not isinstance(turn, int)
            or turn < 0
            or not (last_switch is None or isinstance(last_switch, int))
        ):
            return None
        return current, turn, last_switch

    def save(
        self,
        key: tuple[str, str, str],
        *,
        current_target: str | None,
        turn: int,
        last_switch_turn: int | None,
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO router_state"
                " (platform, chat_id, lane, current_target, turn, last_switch_turn, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (platform, chat_id, lane) DO UPDATE SET"
                " current_target = excluded.current_target, turn = excluded.turn,"
                " last_switch_turn = excluded.last_switch_turn, updated_at = excluded.updated_at",
                (*key, current_target, int(turn), last_switch_turn, self._clock()),
            )
            self._writes += 1
            due = self._writes % STATE_PURGE_EVERY_WRITES == 0
        if due:
            self.purge()

    def purge(self) -> None:
        """Drop expired rows, then the oldest rows beyond ``max_rows``."""
        cutoff = self._clock() - self.ttl_seconds
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM router_state WHERE updated_at < ?", (cutoff,))
            self._connection.execute(
                "DELETE FROM router_state WHERE rowid NOT IN"
                " (SELECT rowid FROM router_state ORDER BY updated_at DESC LIMIT ?)",
                (self.max_rows,),
            )

    def clear(self) -> None:
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM router_state")

    def close(self) -> None:
        with self._lock:
            self._connection.close()


# A store failure never fails the hook; injected test doubles may lack methods.
_STORE_ERRORS = (sqlite3.Error, OSError, AttributeError, TypeError, ValueError)
_UNSET: Any = object()
# Resolved on first use; ``None`` means process-local state only.
_STATE_STORE: Any = _UNSET


def _state_store() -> Any:
    global _STATE_STORE
    if _STATE_STORE is _UNSET:
        _STATE_STORE = RouterStateStore.from_environment()
    return _STATE_STORE


class TurnEntry:
    """One transcript line; an assistant entry is reserved at dispatch and filled on reply.

    Text is stored clipped to the handoff budget, so the buffer stays bounded.
    A reserved General entry keeps ``expect``, the user text General was given,
    until Hermes' ``post_llm_call`` reports the reply to it.
    """

    __slots__ = ("expect", "max_chars", "profile", "role", "text")

    def __init__(
        self,
        role: str,
        profile: str | None,
        text: str | None,
        *,
        max_chars: int,
        expect: str | None = None,
    ) -> None:
        self.role = role
        self.profile = profile
        self.max_chars = max_chars
        self.expect = expect
        self.text: str | None = None
        if text is not None:
            self.record(text)

    def record(self, text: str) -> None:
        self.text = text[: self.max_chars]
        self.expect = None


class ThreadState:
    """Routing state of one (platform, chat_id, thread_id) conversation lane.

    ``transcript`` is the one short-term buffer: Jev's routing context and the
    switch handoff are both built from it.  ``current_target`` is the sticky
    state machine, not conversation text.
    """

    def __init__(self, *, handoff_messages: int) -> None:
        self.current_target: str | None = None
        self.turn = 0
        self.last_switch_turn: int | None = None
        # Room for reserved replies that have not arrived yet.
        self.transcript: deque[TurnEntry] = deque(maxlen=2 * max(handoff_messages, 1))


_THREADS: OrderedDict[tuple[str, str, str], ThreadState] = OrderedDict()


class RouteJob:
    """Plain class (not @dataclass) so importlib.spec_from_file_location reloads work.

    Acceptance tests load this module without registering it in sys.modules first;
    dataclasses then fail looking up cls.__module__.
    """

    def __init__(
        self,
        *,
        target: str,
        message: str,
        platform: str,
        chat_id: str,
        thread_id: str | None,
        decision: RoutingDecision,
        conversation_hint: str | None = None,
        reply_slot: TurnEntry | None = None,
    ) -> None:
        self.target = target
        self.message = message
        self.platform = platform
        self.chat_id = chat_id
        self.thread_id = thread_id
        self.decision = decision
        self.conversation_hint = conversation_hint
        self.reply_slot = reply_slot


class BoundedDispatcher:
    """Run jobs on daemon workers outside the gateway hook.

    The pending queue is bounded: when it is full the dispatch raises, the hook
    returns ``None`` and General keeps the message instead of it being dropped.
    """

    def __init__(
        self,
        *,
        runner: Callable[[Any], None],
        workers: int = DISPATCH_WORKERS,
        max_pending: int = DISPATCH_MAX_PENDING,
    ) -> None:
        self._runner = runner
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=max_pending)
        for index in range(max(1, workers)):
            threading.Thread(
                target=self._work, name=f"router-dispatch-{index}", daemon=True
            ).start()

    def __call__(self, job: Any) -> None:
        try:
            self._queue.put_nowait(job)
        except queue.Full:
            raise RuntimeError("router dispatch queue is full") from None

    def _work(self) -> None:
        while True:
            job = self._queue.get()
            try:
                self._runner(job)
            except Exception as exc:
                logger.error("router_job_crashed error=%s", type(exc).__name__)
            finally:
                self._queue.task_done()


def configure(
    *,
    decider: Callable[..., RoutingDecision] | None = None,
    dispatcher: Callable[[RouteJob], None] | None = None,
    job_runner: Callable[[RouteJob], None] | None = None,
    reset_state: bool = True,
) -> None:
    global _DECIDER, _DISPATCHER, _JOB_RUNNER
    _DECIDER = decider
    _DISPATCHER = dispatcher
    _JOB_RUNNER = job_runner
    if reset_state:
        with _STATE_LOCK:
            _THREADS.clear()
            store = _state_store()
            if store is not None:
                try:
                    store.clear()
                except _STORE_ERRORS as exc:
                    logger.warning("router_state_clear_failed error=%s", type(exc).__name__)


def _default_decider(message: str, conversation_context=None, current_target=None) -> RoutingDecision:
    from router_layer import TypeSafeJevClient, decide

    config = load_router_config()
    client = TypeSafeJevClient.from_environment(config)
    return decide(
        message,
        client=client,
        config=config,
        conversation_context=conversation_context,
        current_target=current_target,
    )


def default_messenger() -> SpecialistMessenger:
    return SpecialistMessenger.from_environment(caller_profile_id="router")


def _default_job_runner(job: RouteJob) -> None:
    from runtime.persona import render_or_original

    class _Renderer:
        def render(self, text: str) -> str:
            return render_or_original(text)

    run_job(job, messenger=default_messenger(), renderer=_Renderer(), poster=HermesSendPoster())


def _split_for_discord(text: str, limit: int = DISCORD_CHUNK_CHARS) -> list[str]:
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        cut = remaining.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(remaining[:cut])
        remaining = remaining[cut:].lstrip("\n")
    if remaining or not chunks:
        chunks.append(remaining)
    return chunks


class HermesSendPoster:
    def __init__(self, *, hermes_bin: str = "hermes", runner: Callable[..., Any] | None = None) -> None:
        self.hermes_bin = hermes_bin or "hermes"
        self._runner = runner or self._run

    @staticmethod
    def _run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.run(argv, capture_output=True, check=False, text=True, timeout=60)

    def post(self, *, platform: str, chat_id: str, thread_id: str | None, text: str) -> None:
        destination = f"{platform}:{chat_id}:{thread_id}" if thread_id else f"{platform}:{chat_id}"
        for chunk in _split_for_discord(text):
            # "--" keeps a body that starts with "-" from being parsed as an option.
            result = self._runner([self.hermes_bin, "send", "--to", destination, "--", chunk])
            returncode = getattr(result, "returncode", 0)
            if returncode != 0:
                raise RuntimeError(f"hermes send exited with {returncode}")


def _post_with_retry(poster: Any, job: RouteJob, text: str) -> bool:
    for attempt in (1, 2):
        try:
            poster.post(
                platform=job.platform,
                chat_id=job.chat_id,
                thread_id=job.thread_id,
                text=text,
            )
            return True
        except Exception as exc:
            logger.warning(
                "router_post_failed target=%s attempt=%d error=%s",
                job.target,
                attempt,
                type(exc).__name__,
            )
    return False


def run_job(
    job: RouteJob,
    *,
    messenger: Any | None = None,
    renderer: Any | None = None,
    poster: Any | None = None,
) -> None:
    """Deliver one routed message and always attempt a reply to the origin thread.

    The original message was already skipped for General, so failures are
    reported to the user instead of being handed back (that could run twice).
    """
    started = time.monotonic()
    try:
        result = (messenger or default_messenger()).send(
            target=job.target,
            message=job.message,
            classification=ROUTED_CLASSIFICATION,
            conversation_hint=job.conversation_hint,
        )
    except Exception as exc:
        result = {"success": False, "status": f"error:{type(exc).__name__}", "output": ""}

    status = str(result.get("status") or ("completed" if result.get("success") else "failed"))
    if result.get("success"):
        output = str(result.get("output") or "")
        _fill_reply(job, output)
        text = renderer.render(output) if renderer is not None else output
    else:
        text = f"{job.target} への依頼は完了しませんでした（status={status}）。"

    posted = poster is not None and _post_with_retry(poster, job, text)
    logger.info(
        "router_job target=%s status=%s posted=%s duration_ms=%d",
        job.target,
        status,
        posted,
        round((time.monotonic() - started) * 1000),
    )


def _history_key(source: Any, *, per_user: bool = False) -> tuple[str, str, str]:
    lane = str(getattr(source, "thread_id", "") or "")
    user_id = str(getattr(source, "user_id", "") or "")
    if per_user and user_id:
        lane = f"{lane}|user:{user_id}"
    return (
        str(getattr(source, "platform", "") or ""),
        str(getattr(source, "chat_id", "") or ""),
        lane,
    )


def _per_user(gateway: Any, source: Any) -> bool:
    """Mirror Hermes' session isolation (``gateway/session.py`` build_session_key).

    By default a thread is shared by its participants while a channel root is
    one session per participant, so one user's sticky agent never captures
    another user's messages at the channel root.
    """
    if getattr(source, "chat_type", None) == "dm":
        return False
    config = getattr(gateway, "config", None)
    if getattr(source, "thread_id", None):
        return bool(getattr(config, "thread_sessions_per_user", False))
    return bool(getattr(config, "group_sessions_per_user", True))


def _thread_state(key: tuple[str, str, str], config: Any) -> ThreadState:
    """Caller holds ``_STATE_LOCK``.  Least recently used threads are forgotten.

    A lane not in memory reads its persisted sticky metadata through, so a
    restart (or LRU eviction) keeps the thread with its agent.
    """
    state = _THREADS.get(key)
    if state is None:
        state = ThreadState(handoff_messages=config.handoff_max_messages)
        _restore_state(key, state)
        _THREADS[key] = state
    _THREADS.move_to_end(key)
    while len(_THREADS) > MAX_TRACKED_THREADS:
        _THREADS.popitem(last=False)
    return state


def _restore_state(key: tuple[str, str, str], state: ThreadState) -> None:
    """Caller holds ``_STATE_LOCK``.  A store failure leaves the lane fresh."""
    store = _state_store()
    if store is None:
        return
    try:
        row = store.load(key)
    except _STORE_ERRORS as exc:
        logger.warning("router_state_load_failed error=%s", type(exc).__name__)
        return
    if row is not None:
        state.current_target, state.turn, state.last_switch_turn = row


def _persist_state(key: tuple[str, str, str], state: ThreadState) -> None:
    """Caller holds ``_STATE_LOCK``.  Write-through of the sticky metadata only."""
    store = _state_store()
    if store is None:
        return
    try:
        store.save(
            key,
            current_target=state.current_target,
            turn=state.turn,
            last_switch_turn=state.last_switch_turn,
        )
    except _STORE_ERRORS as exc:
        logger.warning("router_state_save_failed error=%s", type(exc).__name__)


def _fill_reply(job: RouteJob, text: str) -> None:
    if job.reply_slot is None or not text.strip():
        return
    with _STATE_LOCK:
        job.reply_slot.record(text)


def _origin_label(source: Any) -> str:
    platform = getattr(source, "platform", "")
    platform = str(getattr(platform, "value", platform) or "")
    raw = ":".join(_history_key(source))
    opaque = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return f"Origin: {platform.title()} General thread {opaque}"


def _build_conversation_context(state: ThreadState, config: Any) -> str | None:
    """Deterministic, bounded snapshot: newest turns first, oldest dropped at the limits.

    Caller holds ``_STATE_LOCK``.  Reserved replies that have not arrived are
    skipped, so the lines stay in thread order.  Jev routes on this snapshot
    and a switch hands the same snapshot over, so both see one past.
    """
    budget = config.handoff_max_chars
    blocks: list[str] = []
    for entry in reversed(state.transcript):
        if len(blocks) >= config.handoff_max_messages or budget <= 0:
            break
        if not entry.text:
            continue
        header = "USER:" if entry.role == "user" else f"ASSISTANT via {entry.profile}:"
        text = entry.text.strip()
        room = budget - len(header) - 2
        if len(text) > room:
            if blocks or room <= 1:
                break
            text = text[: room - 1] + "…"
        block = f"{header}\n{text}"
        blocks.append(block)
        budget -= len(block) + 1
    if not blocks:
        return None
    return "\n".join(reversed(blocks))


def _build_handoff(context: str | None, source: Any) -> str | None:
    if context is None:
        return None
    return f"{_origin_label(source)}\n{context}"


def _authorized(gateway: Any, source: Any) -> bool:
    """Hermes runs ``pre_gateway_dispatch`` before its own authorization.

    The router acts only for senders Hermes itself would admit, using Hermes'
    own check; anything else is left to the normal (denying) gateway path.
    Bot-authored messages are left to Hermes' bot loop guard, and a global
    ``hermes pause`` blocks routed turns as it blocks General's.
    """
    if getattr(source, "is_bot", False):
        return False
    check = getattr(gateway, "_is_user_authorized_for_source", None)
    if not callable(check):
        return False
    try:
        if check(source) is not True:
            return False
    except Exception as exc:
        logger.warning("router_auth_check_failed error=%s", type(exc).__name__)
        return False
    try:
        from agent.estop import paused_reply
    except ImportError:
        return True
    try:
        return paused_reply() is None
    except Exception:
        return False


def _dispatcher() -> Callable[[RouteJob], None]:
    global _DISPATCHER
    if _DISPATCHER is None:
        _DISPATCHER = BoundedDispatcher(runner=_JOB_RUNNER or _default_job_runner)
    return _DISPATCHER


def _stay_with_general(
    key: tuple[str, str, str],
    source: Any,
    message: str,
    decision: RoutingDecision,
    current: str | None,
    context: str | None,
    config: Any,
) -> dict[str, str] | None:
    """General handles the turn through the normal gateway flow, never as a job."""
    leaving_specialist = current not in (None, config.entry_profile)
    hint = _build_handoff(context, source) if leaving_specialist else None
    with _STATE_LOCK:
        state = _thread_state(key, config)
        # A classifier failure is not a routing decision: an unrouted thread stays unrouted.
        if not (decision.fallback and decision.reason != "below_threshold"):
            state.turn += 1
            if state.current_target != config.entry_profile:
                state.last_switch_turn = state.turn
            state.current_target = config.entry_profile
            _persist_state(key, state)
    logger.info("router_general reason=%s handoff=%s", decision.reason, hint is not None)
    if hint is None:
        return None
    # Routed turns never entered General's session; carry them in this user turn.
    return {"action": "rewrite", "text": format_conversation_hint(hint, message)}


def _route(
    key: tuple[str, str, str],
    source: Any,
    message: str,
    context: str | None,
    current: str | None,
    config: Any,
) -> dict[str, str] | None:
    decision = (_DECIDER or _default_decider)(
        message, conversation_context=context, current_target=current
    )
    target = decision.target
    if target == config.entry_profile:
        return _stay_with_general(key, source, message, decision, current, context, config)

    try:
        # Refuse to skip a message the target would reject; General keeps it.
        default_messenger().check(target, classification=ROUTED_CLASSIFICATION)
    except RouterError:
        if target == current:
            with _STATE_LOCK:
                # The sticky agent was removed or forbidden: start the thread over.
                state = _thread_state(key, config)
                state.current_target = None
                _persist_state(key, state)
        raise

    switched = target != current
    hint = _build_handoff(context, source) if switched else None
    with _STATE_LOCK:
        state = _thread_state(key, config)
        slot = TurnEntry("assistant", target, None, max_chars=config.handoff_max_chars)
        state.transcript.append(slot)
    _dispatcher()(
        RouteJob(
            target=target,
            message=message,
            platform=getattr(source, "platform", ""),
            chat_id=getattr(source, "chat_id", ""),
            thread_id=getattr(source, "thread_id", None),
            decision=decision,
            conversation_hint=hint,
            reply_slot=slot,
        )
    )
    with _STATE_LOCK:
        state.turn += 1
        if switched:
            state.last_switch_turn = state.turn
        state.current_target = target
        _persist_state(key, state)
    logger.info(
        "router_dispatch target=%s reason=%s switched=%s handoff=%s",
        target,
        decision.reason,
        switched,
        hint is not None,
    )
    return {"action": "skip"}


def _await_general_reply(key: tuple[str, str, str], config: Any, given: str) -> None:
    """Reserve General's reply in thread order; ``post_llm_call`` fills it."""
    with _STATE_LOCK:
        _thread_state(key, config).transcript.append(
            TurnEntry("assistant", config.entry_profile, None, max_chars=config.handoff_max_chars, expect=given)
        )


def _pre_gateway_dispatch(*, event, gateway, session_store) -> dict[str, str] | None:
    del session_store
    recorded: tuple[tuple[str, str, str], Any, str] | None = None
    try:
        source = getattr(event, "source", None)
        if getattr(source, "profile", None) != "general":
            return None
        message = getattr(event, "text", "") or ""
        if not isinstance(message, str) or not message.strip():
            return None
        if message.lstrip().startswith("/"):
            return None
        # Before any state, Jev call or dispatch: this hook runs ahead of Hermes auth.
        if not _authorized(gateway, source):
            return None

        config = load_router_config()
        key = _history_key(source, per_user=_per_user(gateway, source))
        with _STATE_LOCK:
            state = _thread_state(key, config)
            current = state.current_target
            # One snapshot of the past, taken before this turn is recorded: Jev
            # routes on it and a switch hands exactly it over.
            context = _build_conversation_context(state, config)
            state.transcript.append(TurnEntry("user", None, message, max_chars=config.handoff_max_chars))
        recorded = (key, config, message)
        result = _route(key, source, message, context, current, config)
    except RouterError as exc:
        logger.info("router_fallback reason=policy_denied error=%s", type(exc).__name__)
        result = None
    except Exception as exc:
        logger.warning("router_fallback reason=hook_error error=%s", type(exc).__name__)
        result = None
    if recorded is not None and (result or {}).get("action") != "skip":
        # Every non-skip exit leaves the turn to General's normal gateway flow.
        key, config, message = recorded
        try:
            _await_general_reply(key, config, (result or {}).get("text") or message)
        except Exception as exc:
            logger.warning("router_general_reserve_failed error=%s", type(exc).__name__)
    return result


def _general_slot(user_message: str) -> TurnEntry | None:
    """Caller holds ``_STATE_LOCK``.  The newest waiting General entry of exactly one lane.

    ``post_llm_call`` carries no chat or thread id, so the lane is found by the
    text General was given; an exact match wins over one inside a gateway prefix.
    Text waited for in more than one lane is ambiguous and is not recorded.
    """
    exact: dict[tuple[str, str, str], TurnEntry] = {}
    contained: dict[tuple[str, str, str], TurnEntry] = {}
    for key, state in _THREADS.items():
        for entry in state.transcript:
            if entry.expect is None:
                continue
            if entry.expect == user_message:
                exact[key] = entry
            elif entry.expect in user_message:
                contained[key] = entry
    matches = exact or contained
    if len(matches) != 1:
        return None
    return next(iter(matches.values()))


def _post_llm_call(**kwargs: Any) -> None:
    """Record General's final user-visible reply (after ``transform_llm_output``)."""
    try:
        user_message = kwargs.get("user_message")
        response = kwargs.get("assistant_response")
        if not isinstance(user_message, str) or not isinstance(response, str):
            return None
        # Empty or an intentional [SILENT]: the gateway sends nothing to the user.
        if response.strip() in ("", "[SILENT]"):
            return None
        with _STATE_LOCK:
            slot = _general_slot(user_message)
            if slot is not None:
                slot.record(response)
        if slot is not None:
            logger.info("router_general_reply recorded=True")
    except Exception as exc:
        logger.warning("router_general_reply_failed error=%s", type(exc).__name__)
    return None


def register(ctx) -> None:
    ctx.register_hook("pre_gateway_dispatch", _pre_gateway_dispatch)
    ctx.register_hook("post_llm_call", _post_llm_call)
