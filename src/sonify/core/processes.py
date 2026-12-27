"""Play speech in a child process, with bounded cleanup."""

import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

from .errors import SonifyError
from .instrumentation import LOGGER, log_failure, playback_error, stage


def stop_process(process: subprocess.Popen, timeout: float = 2.0) -> None:
    """Terminate, escalate to kill if necessary, and reap the child."""
    if process.poll() is None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        process.wait()


def wait_playback(
    process: subprocess.Popen, audio: Path, *, cancelled: threading.Event | None = None
) -> None:
    """Wait for playback to end or be cancelled, and report player errors."""
    with stage("playback"):
        while cancelled is None or not cancelled.is_set():
            try:
                returncode = process.wait(timeout=None if cancelled is None else 0.1)
                break
            except subprocess.TimeoutExpired:
                continue
        else:
            return
        if cancelled is not None and cancelled.is_set():
            return
    if returncode != 0:
        LOGGER.error("playback returncode=%s", returncode)
        raise SonifyError(playback_error(audio, returncode))


def play_speech(
    synthesize: Callable[[Callable[[Path], None]], Path],
    start: Callable[[Path, threading.Event], subprocess.Popen | None],
    *,
    cancelled: threading.Event | None = None,
) -> None:
    """Synthesize and play speech, starting early when the engine allows it.

    ``synthesize`` may pass its callback a file that is playable but still growing.
    ``start`` receives the file and an event set once the file is complete; it
    returns no player if the job was cancelled.
    """
    complete = threading.Event()
    player: subprocess.Popen | None = None

    def start_early(audio: Path) -> None:
        nonlocal player
        try:
            player = start(audio, complete)
        except Exception as exc:
            # Not an engine failure: retried below, where the error is reported.
            log_failure("early-playback", exc)

    try:
        audio = synthesize(start_early)
        complete.set()
        if player is None:
            player = start(audio, complete)
        if player is not None:
            wait_playback(player, audio, cancelled=cancelled)
    finally:
        complete.set()
        if player is not None and player.poll() is None:
            stop_process(player)
