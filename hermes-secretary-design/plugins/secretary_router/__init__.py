from __future__ import annotations

"""Route general-gateway messages to policy-approved specialists via Jev."""

import logging
import queue
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from router_layer import RoutingDecision, load_router_config
from runtime.router import RouterError, SpecialistMessenger

logger = logging.getLogger("oci_hermes.router")

ROUTED_CLASSIFICATION = "CONFIDENTIAL"
DISCORD_CHUNK_CHARS = 1900
DISPATCH_WORKERS = 2
DISPATCH_MAX_PENDING = 8

_DECIDER: Callable[..., RoutingDecision] | None = None
_DISPATCHER: Callable[[Any], None] | None = None
_JOB_RUNNER: Callable[[Any], None] | None = None
_HISTORY: dict[tuple[str, str, str], deque[str]] = {}
_HISTORY_LOCK = threading.Lock()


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
    ) -> None:
        self.target = target
        self.message = message
        self.platform = platform
        self.chat_id = chat_id
        self.thread_id = thread_id
        self.decision = decision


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
) -> None:
    global _DECIDER, _DISPATCHER, _JOB_RUNNER
    _DECIDER = decider
    _DISPATCHER = dispatcher
    _JOB_RUNNER = job_runner
    with _HISTORY_LOCK:
        _HISTORY.clear()


def _default_decider(message: str, history=None) -> RoutingDecision:
    from router_layer import TypeSafeJevClient, decide

    config = load_router_config()
    client = TypeSafeJevClient.from_environment(config)
    return decide(message, client=client, config=config, history=history)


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
        )
    except Exception as exc:
        result = {"success": False, "status": f"error:{type(exc).__name__}", "output": ""}

    status = str(result.get("status") or ("completed" if result.get("success") else "failed"))
    if result.get("success"):
        output = str(result.get("output") or "")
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


def _history_key(source: Any) -> tuple[str, str, str]:
    return (
        str(getattr(source, "platform", "") or ""),
        str(getattr(source, "chat_id", "") or ""),
        str(getattr(source, "thread_id", "") or ""),
    )


def _recent_history(key: tuple[str, str, str]) -> list[str]:
    with _HISTORY_LOCK:
        return list(_HISTORY.get(key, ()))


def _remember(key: tuple[str, str, str], message: str, limit: int) -> None:
    if limit <= 0:
        return
    with _HISTORY_LOCK:
        _HISTORY.setdefault(key, deque(maxlen=limit)).append(message)


def _dispatcher() -> Callable[[RouteJob], None]:
    global _DISPATCHER
    if _DISPATCHER is None:
        _DISPATCHER = BoundedDispatcher(runner=_JOB_RUNNER or _default_job_runner)
    return _DISPATCHER


def _pre_gateway_dispatch(*, event, gateway, session_store) -> dict[str, str] | None:
    del gateway, session_store
    try:
        source = getattr(event, "source", None)
        if getattr(source, "profile", None) != "general":
            return None
        message = getattr(event, "text", "") or ""
        if not isinstance(message, str) or not message.strip():
            return None
        if message.lstrip().startswith("/"):
            return None

        config = load_router_config()
        key = _history_key(source)
        history = _recent_history(key)
        _remember(key, message, config.history_messages)

        decision = (_DECIDER or _default_decider)(message, history=history)
        if decision.target == config.entry_profile or decision.fallback:
            return None
        # Refuse to skip a message the target would reject; General keeps it.
        default_messenger().check(decision.target, classification=ROUTED_CLASSIFICATION)
        _dispatcher()(
            RouteJob(
                target=decision.target,
                message=message,
                platform=getattr(source, "platform", ""),
                chat_id=getattr(source, "chat_id", ""),
                thread_id=getattr(source, "thread_id", None),
                decision=decision,
            )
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
