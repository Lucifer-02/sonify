"""Play synthesized audio with a desktop media player."""

import contextlib
import logging
import shutil
import subprocess
from pathlib import Path

from ..core import tts
from ..core.errors import SonifyError
from ..core.instrumentation import LOGGER, stage
from ..core.processes import wait_playback
from .paths import voice_dir


def start_playback(audio: Path, speed: float = tts.DEFAULT_SPEED) -> subprocess.Popen:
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
            return subprocess.Popen(
                [*command, str(audio)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=errors,
            )


def speak(
    value: str,
    target: str,
    output_dir: Path,
    engine: tts.Engine = tts.DEFAULT_ENGINE,
    voice: str | None = None,
    speed: float = tts.DEFAULT_SPEED,
    fast_tts_bin: str | None = None,
    fast_tts_jobs: int = tts.DEFAULT_FAST_TTS_JOBS,
) -> None:
    output = tts.synthesize(
        value,
        target,
        output_dir,
        engine,
        voice,
        voice_dir(),
        fast_tts_bin=fast_tts_bin,
        fast_tts_jobs=fast_tts_jobs,
    )
    player = start_playback(output, speed)
    wait_playback(player, output)
