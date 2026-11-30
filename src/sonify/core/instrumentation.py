"""Platform-independent logging helpers for core operations."""

import contextlib
import logging
import re
import time
import traceback
from collections.abc import Iterator
from pathlib import Path

LOGGER = logging.getLogger("sonify")
LOGGER.addHandler(logging.NullHandler())


def log_failure(stage: str, exc: BaseException) -> None:
    """Include stack locations without storing text or URLs in exception messages."""
    LOGGER.error("stage=%s error=%s", stage, type(exc).__name__)
    if exc.__traceback__ is not None:
        for frame in traceback.extract_tb(exc.__traceback__):
            LOGGER.debug(
                "stack file=%s line=%d function=%s",
                frame.filename,
                frame.lineno,
                frame.name,
            )


def redact_urls(value: str) -> str:
    """Hide URLs, which may carry selected text or keys, in diagnostics."""
    return re.sub(r"https?://\S+", "[URL]", value)


def playback_error(audio: Path, returncode: int) -> str:
    """Record a bounded player diagnostic before temporary files are removed."""
    try:
        with audio.with_suffix(".player.log").open("rb") as errors:
            errors.seek(0, 2)
            errors.seek(max(0, errors.tell() - 2048))
            detail = errors.read(2048).decode("utf-8", errors="replace").strip()
    except OSError:
        detail = ""
    if detail:
        detail = redact_urls(detail)
        LOGGER.error("playback returncode=%s diagnostic=%s", returncode, detail)
    return f"Không thể phát âm thanh (mã thoát {returncode})."


@contextlib.contextmanager
def stage(name: str) -> Iterator[None]:
    if not LOGGER.isEnabledFor(logging.INFO):
        yield
        return
    start = time.perf_counter()
    LOGGER.info("stage=%s started", name)
    try:
        yield
    except BaseException as exc:
        log_failure(name, exc)
        raise
    finally:
        LOGGER.info("stage=%s elapsed=%.3fs", name, time.perf_counter() - start)
