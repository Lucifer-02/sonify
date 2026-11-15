"""Bounded cleanup for child processes that may ignore termination."""

import subprocess
import threading
from pathlib import Path

from .errors import SonifyError
from .instrumentation import LOGGER, playback_error, stage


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
    """Wait for playback with shared error reporting and child cleanup."""
    try:
        with stage("playback"):
            if cancelled is None:
                returncode = process.wait()
            else:
                while not cancelled.is_set():
                    try:
                        returncode = process.wait(timeout=0.1)
                        break
                    except subprocess.TimeoutExpired:
                        continue
                else:
                    return
                if cancelled.is_set():
                    return
        if returncode != 0:
            LOGGER.error("playback returncode=%s", returncode)
            raise SonifyError(playback_error(audio, returncode))
    finally:
        if process.poll() is None:
            stop_process(process)
