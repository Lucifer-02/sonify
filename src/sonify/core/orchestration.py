"""State machine for translation and cancellable speech playback."""

import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from enum import Enum, auto
from pathlib import Path
from typing import Protocol

from . import translator, tts
from .errors import SonifyError, TranslationError
from .instrumentation import LOGGER, log_failure, stage
from .processes import stop_process, wait_playback
from .result import Err


class Synthesize(Protocol):
    def __call__(
        self,
        value: str,
        target: str,
        output_dir: Path,
        engine: tts.Engine,
        voice: str | None,
        /,
        *,
        cancelled: threading.Event,
        fast_tts_bin: str | None,
        fast_tts_jobs: int,
    ) -> Path: ...


# Unfinished workers kept before new jobs are refused, so repeated hotkey
# presses cannot accumulate threads blocked on network or Piper.
MAX_WORKERS = 4


class State(Enum):
    IDLE = auto()
    EXTRACTING = auto()
    TRANSLATING = auto()
    SYNTHESIZING = auto()
    PLAYING = auto()
    CANCELLING = auto()


NEXT = {
    State.IDLE: {State.EXTRACTING},
    State.EXTRACTING: {State.TRANSLATING, State.IDLE, State.CANCELLING},
    State.TRANSLATING: {State.SYNTHESIZING, State.IDLE, State.CANCELLING},
    State.SYNTHESIZING: {State.PLAYING, State.IDLE, State.CANCELLING},
    State.PLAYING: {State.IDLE, State.CANCELLING},
    State.CANCELLING: {State.IDLE, State.EXTRACTING},
}


class Job:
    def __init__(self) -> None:
        self.cancelled = threading.Event()
        self.player: subprocess.Popen[bytes] | None = None
        self.identifier = uuid.uuid4().hex[:8]


class Orchestrator:
    def __init__(
        self,
        extract: Callable[[str], str],
        synthesize: Synthesize,
        start_playback: Callable[[Path, float], subprocess.Popen[bytes]],
        *,
        synthesis_wait: float = 10.0,
        on_error: Callable[[str, Exception | TranslationError], None] | None = None,
    ) -> None:
        self.lock = threading.Lock()
        self.synthesis_lock = threading.Lock()
        self.state = State.IDLE
        self.current: Job | None = None
        self.workers: set[threading.Thread] = set()
        self.cancelling: set[Job] = set()
        self.closed = False
        # Read and update under self.lock, alongside the current job's state.
        self.last_error: Exception | TranslationError | None = None
        # Keeps HTTPS connections warm between hotkey presses.
        self.sessions = translator.SessionPool(max_idle=MAX_WORKERS)
        self.synthesis_wait = synthesis_wait
        self.on_error = on_error
        self.extract = extract
        self.synthesize = synthesize
        self.start_playback = start_playback

    def _transition(self, next_state: State) -> None:
        if next_state not in NEXT[self.state]:
            raise RuntimeError(
                f"Invalid transition: {self.state.name} -> {next_state.name}"
            )
        self.state = next_state
        LOGGER.debug(
            "job=%s state=%s",
            self.current.identifier if self.current else "none",
            next_state.name,
        )

    def toggle(self, request: Mapping[str, str | None]) -> str:
        with self.lock:
            if self.closed:
                raise SonifyError("Sonify đang tắt; hãy khởi động lại daemon.")
            if self.current is not None:
                self._cancel_locked()
                return "stopped"
            if len(self.workers) >= MAX_WORKERS:
                raise SonifyError("Tác vụ cũ chưa thoát; hãy thử lại sau vài giây.")
            job = Job()
            worker = threading.Thread(
                target=self._run,
                args=(job, dict(request)),
                daemon=True,
                name=f"job-{job.identifier}",
            )
            self.current = job
            self._transition(State.EXTRACTING)
            self.workers.add(worker)
            try:
                # Registration and start are atomic with respect to shutdown.
                worker.start()
            except RuntimeError:
                self.workers.discard(worker)
                self.current = None
                self._transition(State.CANCELLING if self.cancelling else State.IDLE)
                raise
            self.last_error = None
        return "started"

    def shutdown(self) -> None:
        """Reject new work and allow subprocess cleanup before daemon exit."""
        deadline = time.monotonic() + 3.0
        with self.lock:
            self.closed = True
            self._cancel_locked()
            workers = list(self.workers)
        for worker in workers:
            if worker is not threading.current_thread() and worker.ident is not None:
                worker.join(timeout=max(0, deadline - time.monotonic()))
        # Workers still running return their session to the closed pool,
        # which closes it instead of keeping it idle.
        self.sessions.close()

    def stop(self) -> None:
        with self.lock:
            self._cancel_locked()

    def _cancel_locked(self) -> None:
        job = self.current
        if job is None:
            return
        job.cancelled.set()
        self.cancelling.add(job)
        LOGGER.info("job=%s cancelled", job.identifier)
        if job.player is not None and job.player.poll() is None:
            try:
                job.player.terminate()
            except OSError as exc:
                log_failure("cancel-player", exc)
        self.current = None
        self._transition(State.CANCELLING)

    def _advance(self, job: Job, next_state: State) -> bool:
        with self.lock:
            if self.current is not job or job.cancelled.is_set():
                return False
            self._transition(next_state)
            return True

    def _run(self, job: Job, request: Mapping[str, str | None]) -> None:
        failure: Exception | TranslationError | None = None
        try:
            if job.cancelled.is_set():
                return
            original = request.get("text")
            if original is None:
                with stage("selection"):
                    original = self.extract(request.get("selection_backend") or "auto")
            if not self._advance(job, State.TRANSLATING):
                return
            result = translator.translate(
                original,
                str(request["target"]),
                str(request["source"]),
                cancelled=job.cancelled,
                session_pool=self.sessions,
            )
            if isinstance(result, Err):
                if not job.cancelled.is_set():
                    failure = result.error
                    LOGGER.error(
                        "job=%s translation failed code=%s",
                        job.identifier,
                        result.error.code,
                    )
                return
            translated = result.value
            if not self._advance(job, State.SYNTHESIZING):
                return
            with tempfile.TemporaryDirectory(prefix="sonify-") as temp_dir:
                engine = tts.engine_from(request.get("tts_engine"))
                # Only engines using the shared Piper model need serialization.
                locked = False
                try:
                    if engine in {"piper", "auto"}:
                        deadline = time.monotonic() + self.synthesis_wait
                        while not job.cancelled.is_set():
                            locked = self.synthesis_lock.acquire(timeout=0.1)
                            if locked:
                                break
                            if time.monotonic() >= deadline:
                                raise SonifyError(
                                    "Piper vẫn đang xử lý tác vụ cũ; hãy thử lại sau."
                                )
                    if job.cancelled.is_set():
                        return
                    audio = self.synthesize(
                        translated,
                        str(request["target"]),
                        Path(temp_dir),
                        engine,
                        request.get("voice"),
                        cancelled=job.cancelled,
                        fast_tts_bin=request.get("fast_tts_bin"),
                        fast_tts_jobs=tts.fast_tts_jobs(
                            request.get("fast_tts_jobs") or tts.DEFAULT_FAST_TTS_JOBS
                        ),
                    )
                finally:
                    if locked:
                        self.synthesis_lock.release()
                if not self._advance(job, State.PLAYING):
                    return
                # Never hold the control lock while spawning an external player.
                player = self.start_playback(
                    audio, float(request.get("speed") or tts.DEFAULT_SPEED)
                )
                with self.lock:
                    job.player = player
                    stale = self.current is not job or job.cancelled.is_set()
                if stale:
                    stop_process(player)
                    return
                wait_playback(player, audio, cancelled=job.cancelled)
        except Exception as exc:
            failure = exc
            log_failure(f"job-{job.identifier}", exc)
        finally:
            with self.lock:
                report_error = (
                    failure is not None
                    and self.current is job
                    and not job.cancelled.is_set()
                )
                if report_error:
                    self.last_error = failure
                if self.current is job:
                    self.current = None
                    pending = self.cancelling - {job}
                    self._transition(State.CANCELLING if pending else State.IDLE)
                self.workers.discard(threading.current_thread())
                self.cancelling.discard(job)
                if (
                    self.current is None
                    and self.state is State.CANCELLING
                    and not self.cancelling
                ):
                    self._transition(State.IDLE)
            if report_error and self.on_error is not None and failure is not None:
                try:
                    self.on_error(job.identifier, failure)
                except Exception as exc:
                    log_failure("error-callback", exc)
