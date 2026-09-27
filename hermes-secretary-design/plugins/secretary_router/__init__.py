from __future__ import annotations

"""Route general-gateway messages to policy-approved specialists via Jev.

Routing is sticky per Discord thread: the thread keeps its current agent until
Jev gives strong evidence for another one, and only a switch carries a bounded
handoff of the thread's recent turns.  Hermes sessions and Bot Chats stay the
canonical conversation state; the per-thread state here is process-local
routing metadata plus a small transport buffer, and is lost on restart.
"""

import hashlib
import logging
import queue
import subprocess
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from typing import Any

from router_layer import RoutingDecision, load_router_config
from runtime.router import RouterError, SpecialistMessenger, format_conversation_hint

logger = logging.getLogger("oci_hermes.router")

ROUTED_CLASSIFICATION = "CONFIDENTIAL"
DISCORD_CHUNK_CHARS = 1900
DISPATCH_WORKERS = 2
DISPATCH_MAX_PENDING = 8
MAX_TRACKED_THREADS = 512

_DECIDER: Callable[..., RoutingDecision] | None = None
_DISPATCHER: Callable[[Any], None] | None = None
_JOB_RUNNER: Callable[[Any], None] | None = None
_STATE_LOCK = threading.Lock()


class TurnEntry:
    """One handoff line; an assistant entry is reserved at dispatch and filled on reply.

    Text is stored clipped to the handoff budget, so the buffer stays bounded.
    """

    __slots__ = ("max_chars", "profile", "role", "text")

    def __init__(self, role: str, profile: str | None, text: str | None, *, max_chars: int) -> None:
        self.role = role
        self.profile = profile
        self.max_chars = max_chars
        self.text: str | None = None
        if text is not None:
            self.record(text)

    def record(self, text: str) -> None:
        self.text = text[: self.max_chars]


class ThreadState:
    """Routing state of one (platform, chat_id, thread_id) conversation lane."""

    def __init__(self, *, history_messages: int, handoff_messages: int) -> None:
        self.current_target: str | None = None
        self.turn = 0
        self.last_switch_turn: int | None = None
        # Recent user messages for the Jev state only.
        self.history: deque[str] = deque(maxlen=history_messages)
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


def _default_decider(message: str, history=None, current_target=None) -> RoutingDecision:
    from router_layer import TypeSafeJevClient, decide

    config = load_router_config()
    client = TypeSafeJevClient.from_environment(config)
    return decide(
        message, client=client, config=config, history=history, current_target=current_target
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
    """Caller holds ``_STATE_LOCK``.  Least recently used threads are forgotten."""
    state = _THREADS.get(key)
    if state is None:
        state = ThreadState(
            history_messages=config.history_messages,
            handoff_messages=config.handoff_max_messages,
        )
        _THREADS[key] = state
    _THREADS.move_to_end(key)
    while len(_THREADS) > MAX_TRACKED_THREADS:
        _THREADS.popitem(last=False)
    return state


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


def _build_handoff(state: ThreadState, source: Any, config: Any) -> str | None:
    """Deterministic, bounded handoff: newest turns first, oldest dropped at the limits.

    Caller holds ``_STATE_LOCK``.  Reserved replies that have not arrived are
    skipped, so the lines stay in thread order.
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
    return "\n".join([_origin_label(source), *reversed(blocks)])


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
    config: Any,
) -> dict[str, str] | None:
    """General handles the turn through the normal gateway flow, never as a job."""
    with _STATE_LOCK:
        state = _thread_state(key, config)
        leaving_specialist = current not in (None, config.entry_profile)
        hint = _build_handoff(state, source, config) if leaving_specialist else None
        state.transcript.append(TurnEntry("user", None, message, max_chars=config.handoff_max_chars))
        # A classifier failure is not a routing decision: an unrouted thread stays unrouted.
        if not (decision.fallback and decision.reason != "below_threshold"):
            state.turn += 1
            if state.current_target != config.entry_profile:
                state.last_switch_turn = state.turn
            state.current_target = config.entry_profile
    logger.info("router_general reason=%s handoff=%s", decision.reason, hint is not None)
    if hint is None:
        return None
    # Routed turns never entered General's session; carry them in this user turn.
    return {"action": "rewrite", "text": format_conversation_hint(hint, message)}


def _pre_gateway_dispatch(*, event, gateway, session_store) -> dict[str, str] | None:
    del session_store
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
            history = list(state.history)
            current = state.current_target
            state.history.append(message)

        decision = (_DECIDER or _default_decider)(
            message, history=history, current_target=current
        )
        target = decision.target
        if target == config.entry_profile:
            return _stay_with_general(key, source, message, decision, current, config)

        try:
            # Refuse to skip a message the target would reject; General keeps it.
            default_messenger().check(target, classification=ROUTED_CLASSIFICATION)
        except RouterError:
            with _STATE_LOCK:
                state = _thread_state(key, config)
                state.transcript.append(TurnEntry("user", None, message, max_chars=config.handoff_max_chars))
                if target == current:
                    # The sticky agent was removed or forbidden: start the thread over.
                    state.current_target = None
            raise

        switched = target != current
        with _STATE_LOCK:
            state = _thread_state(key, config)
            hint = _build_handoff(state, source, config) if switched else None
            state.transcript.append(TurnEntry("user", None, message, max_chars=config.handoff_max_chars))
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
        logger.info(
            "router_dispatch target=%s reason=%s switched=%s handoff=%s",
            target,
            decision.reason,
            switched,
            hint is not None,
        )
        return {"action": "skip"}
    except RouterError as exc:
        logger.info("router_fallback reason=policy_denied error=%s", type(exc).__name__)
        return None
    except Exception as exc:
        logger.warning("router_fallback reason=hook_error error=%s", type(exc).__name__)
        return None


def register(ctx) -> None:
    ctx.register_hook("pre_gateway_dispatch", _pre_gateway_dispatch)
