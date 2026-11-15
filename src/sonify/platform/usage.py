"""Bounded, asynchronous JSONL archives of successful desktop selections."""

import atexit
import fcntl
import json
import os
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from ..core.instrumentation import LOGGER

MAX_RECORDS = 256
MAX_BYTES = 8 * 1024 * 1024
BATCH_SIZE = 32
FLUSH_INTERVAL = 0.25
SHUTDOWN_TIMEOUT = 1.0
LOCK_TIMEOUT = 0.25


def usage_dir() -> Path:
    """Return the archive directory, independently of operational logging."""
    if custom := os.environ.get("SONIFY_USAGE_DIR"):
        return Path(custom).expanduser()
    base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    return base / "sonify" / "usage"


@dataclass(frozen=True, slots=True)
class SelectionEvent:
    text: str
    backend: str
    timestamp_ns: int
    memory_bytes: int


@dataclass(frozen=True)
class RecordingStats:
    enabled: bool
    pending: int
    written: int
    dropped: int
    failed: int


class SelectionRecorder:
    """Enqueue without disk I/O; retain at most one bounded batch/queue budget."""

    def __init__(
        self,
        directory: Path,
        *,
        max_records: int = MAX_RECORDS,
        max_bytes: int = MAX_BYTES,
        batch_size: int = BATCH_SIZE,
        flush_interval: float = FLUSH_INTERVAL,
    ) -> None:
        if min(max_records, max_bytes, batch_size) <= 0 or flush_interval <= 0:
            raise ValueError("Recorder limits must be positive")
        self.directory = directory
        self.max_records = max_records
        self.max_bytes = max_bytes
        self.batch_size = batch_size
        self.flush_interval = flush_interval
        self._condition = threading.Condition()
        self._queue: deque[SelectionEvent] = deque()
        self._enabled = True
        self._closed = False
        # In-flight records remain charged until the writer releases them.
        self._pending = self._pending_bytes = 0
        self._written = self._dropped = self._failed = 0
        self._worker = threading.Thread(
            target=self._run, name="selection-archive", daemon=True
        )
        self._worker.start()

    def record(self, text: str, backend: str) -> bool:
        """Accept a selection or count a dropped event; never wait for storage."""
        with self._condition:
            if not self._enabled or self._closed:
                return False
            # CPython's string size is O(1); avoid UTF-8 encoding on the caller.
            memory = sys.getsizeof(text) + sys.getsizeof(backend) + 256
            if (
                self._pending >= self.max_records
                or self._pending_bytes + memory > self.max_bytes
            ):
                self._dropped += 1
                return False
            self._queue.append(SelectionEvent(text, backend, time.time_ns(), memory))
            self._pending += 1
            self._pending_bytes += memory
            self._condition.notify()
            return True

    def set_enabled(self, enabled: bool) -> None:
        """Toggle collection without starting another worker or waiting for I/O."""
        with self._condition:
            self._enabled = enabled and not self._closed
            self._condition.notify_all()

    def stats(self) -> RecordingStats:
        with self._condition:
            return RecordingStats(
                self._enabled,
                self._pending,
                self._written,
                self._dropped,
                self._failed,
            )

    def close(self, timeout: float = SHUTDOWN_TIMEOUT) -> bool:
        """Drain accepted events on normal exit, with a bounded wait."""
        with self._condition:
            self._enabled = False
            self._closed = True
            self._condition.notify_all()
        self._worker.join(timeout=max(0.0, timeout))
        return not self._worker.is_alive()

    def _run(self) -> None:
        while True:
            with self._condition:
                while not self._queue:
                    if self._closed:
                        return
                    self._condition.wait()
                deadline = time.monotonic() + self.flush_interval
                while (
                    self._enabled
                    and not self._closed
                    and len(self._queue) < self.batch_size
                ):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._condition.wait(remaining)
                batch = [
                    self._queue.popleft()
                    for _ in range(min(len(self._queue), self.batch_size))
                ]
            try:
                written, failed = self._write_batch(batch)
            except Exception as exc:
                # Recording must never interrupt translation or expose content
                # through operational errors, including unexpected writer errors.
                LOGGER.warning("selection archive error=%s", type(exc).__name__)
                written, failed = 0, len(batch)
            with self._condition:
                self._written += written
                self._failed += failed
                self._pending -= len(batch)
                self._pending_bytes -= sum(event.memory_bytes for event in batch)
                batch.clear()
                self._condition.notify_all()

    def _write_batch(self, batch: list[SelectionEvent]) -> tuple[int, int]:
        groups: dict[str, list[dict[str, str | int]]] = {}
        for event in batch:
            timestamp = datetime.fromtimestamp(event.timestamp_ns / 1_000_000_000, UTC)
            groups.setdefault(timestamp.date().isoformat(), []).append(
                {
                    "schema_version": 1,
                    "event_id": uuid.uuid4().hex,
                    "timestamp": timestamp.isoformat(),
                    "backend": event.backend,
                    "text": event.text,
                    "characters": len(event.text),
                }
            )
        written = failed = 0
        for date, records in groups.items():
            try:
                payload = "".join(
                    json.dumps(record, ensure_ascii=False) + "\n" for record in records
                ).encode("utf-8")
                self._append(self.directory / f"selections-{date}.jsonl", payload)
                written += len(records)
            except (OSError, UnicodeError) as exc:
                failed += len(records)
                LOGGER.warning("selection archive error=%s", type(exc).__name__)
        return written, failed

    def _append(self, path: Path, payload: bytes) -> None:
        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        lock_fd = os.open(f"{path}.lock", os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(lock_fd, "wb") as lock:
            deadline = time.monotonic() + LOCK_TIMEOUT
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Selection archive lock timeout") from None
                    time.sleep(0.01)
            descriptor = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "ab", buffering=0) as output:
                os.fchmod(output.fileno(), 0o600)
                original_size = os.fstat(output.fileno()).st_size
                remaining = memoryview(payload)
                try:
                    while remaining:
                        written = output.write(remaining)
                        if not written:
                            raise OSError("Selection archive write made no progress")
                        remaining = remaining[written:]
                except OSError:
                    # Keep a failed partial batch from corrupting the next JSON
                    # line. The cross-process lock covers both write and rollback.
                    os.ftruncate(output.fileno(), original_size)
                    raise


_recorder: SelectionRecorder | None = None
_configuration_lock = threading.Lock()


def configure(enabled: bool = False) -> None:
    """Enable recording separately from debug; create no files on the caller."""
    global _recorder
    with _configuration_lock:
        if _recorder is None:
            if enabled:
                _recorder = SelectionRecorder(usage_dir())
        else:
            _recorder.set_enabled(enabled)


def record_selection(text: str, backend: str) -> bool:
    """Record one successful extraction, if enabled for this process."""
    recorder = _recorder
    return recorder.record(text, backend) if recorder is not None else False


def stats() -> RecordingStats | None:
    recorder = _recorder
    return recorder.stats() if recorder is not None else None


def shutdown(timeout: float = SHUTDOWN_TIMEOUT) -> bool:
    """Stop recording and drain on CLI exit or daemon shutdown."""
    global _recorder
    with _configuration_lock:
        recorder, _recorder = _recorder, None
    if recorder is None:
        return True
    completed = recorder.close(timeout)
    if not completed:
        LOGGER.warning("selection archive shutdown timed out")
    return completed


atexit.register(shutdown)
