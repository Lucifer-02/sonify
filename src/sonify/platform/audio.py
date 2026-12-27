"""Play synthesized audio with a desktop media player."""

import contextlib
import logging
import shutil
import subprocess
import threading
from dataclasses import replace
from pathlib import Path
from typing import BinaryIO

from ..core import tts
from ..core.errors import SonifyError
from ..core.instrumentation import LOGGER, stage
from ..core.processes import play_speech
from .paths import voice_dir


def _feed(
    source: BinaryIO, player: subprocess.Popen[bytes], complete: threading.Event
) -> None:
    """Copy a growing file to the player until it is complete or the player exits.

    The file lets the engine finish at full speed instead of at listening speed.
    """
    assert player.stdin is not None
    # The player closes the pipe when it is stopped.
    with contextlib.suppress(OSError), source, player.stdin as sink:
        while player.poll() is None:
            # Read the event first, so data written before it is never missed.
            finished = complete.is_set()
            if data := source.read(64 * 1024):
                sink.write(data)
                sink.flush()
            elif finished:
                return
            else:
                complete.wait(0.02)


def start_playback(
    audio: Path,
    speed: float = tts.DEFAULT_SPEED,
    complete: threading.Event | None = None,
) -> subprocess.Popen[bytes]:
    """Play a file, following it while it grows until ``complete`` is set."""
    growing = complete is not None and not complete.is_set()
    if not 0.5 <= speed <= 2.0:
        raise SonifyError("Tốc độ phát phải từ 0.5 đến 2.0.")
    if shutil.which("mpv"):
        command = ["mpv", "--no-video", "--really-quiet"]
        if speed != 1.0:
            command.append(f"--speed={speed}")
    elif shutil.which("ffplay"):
        command = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "error"]
        if speed != 1.0:
            command.extend(["-af", f"atempo={speed}"])
    else:
        raise SonifyError("Cần cài ffplay hoặc mpv để phát âm thanh.")
    LOGGER.info("playback player=%s speed=%s", command[0], speed)
    with stage("playback-start"):
        capture = (
            audio.with_suffix(".player.log").open("wb")
            if LOGGER.isEnabledFor(logging.DEBUG)
            else contextlib.nullcontext(subprocess.DEVNULL)
        )
        with capture as errors:
            if complete is None or not growing:
                return subprocess.Popen(
                    [*command, str(audio)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=errors,
                )
            # Opened here because the file may be deleted before the thread runs.
            source = audio.open("rb")
            try:
                player = subprocess.Popen(
                    [*command, "-"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=errors,
                )
            except BaseException:
                source.close()
                raise
    threading.Thread(
        target=_feed, args=(source, player, complete), daemon=True, name="feed-player"
    ).start()
    return player


def synthesize(
    text: str,
    language: str,
    output_dir: Path,
    options: tts.TtsOptions,
    *,
    cancelled: threading.Event | None = None,
    on_start: tts.OnStart | None = None,
) -> Path:
    """Create speech, finding installed voices in the user data directory."""
    if options.voice_directory is None:
        options = replace(options, voice_directory=voice_dir(options.settings))
    return tts.synthesize(
        text, language, output_dir, options, cancelled=cancelled, on_start=on_start
    )


def speak(
    text: str,
    language: str,
    output_dir: Path,
    options: tts.TtsOptions,
    speed: float = tts.DEFAULT_SPEED,
) -> None:
    play_speech(
        lambda on_start: synthesize(
            text, language, output_dir, options, on_start=on_start
        ),
        lambda audio, complete: start_playback(audio, speed, complete),
    )
