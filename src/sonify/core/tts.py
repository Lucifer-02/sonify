"""Select and run Piper, gTTS, or the fast-tts CLI."""

import contextlib
import os
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Literal

from .errors import SonifyError
from .instrumentation import LOGGER, redact_urls, stage
from .processes import stop_process

Engine = Literal["piper", "gtts", "auto", "fast-tts"]
DEFAULT_ENGINE: Engine = "fast-tts"
DEFAULT_SPEED = 2.0
DEFAULT_TIMEOUT = 180.0
DEFAULT_FAST_TTS_JOBS = 8
ENGINES = ("fast-tts", "gtts", "piper", "auto")

PIPER_VOICES = {
    "vi": "vi_VN-vais1000-medium",
    "en": "en_US-lessac-medium",
}


def engine_from(value: str | None) -> Engine:
    if value is None or value in ENGINES:
        return value or DEFAULT_ENGINE
    raise SonifyError(f"Engine TTS không hợp lệ: {value}")


def fast_tts_jobs(value: int | str) -> int:
    """Validate the concurrency limit supported by fast-tts."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise SonifyError("fast-tts jobs phải là số nguyên từ 1 đến 32.")
    try:
        jobs = int(value)
    except (TypeError, ValueError) as exc:
        raise SonifyError("fast-tts jobs phải là số nguyên từ 1 đến 32.") from exc
    if not 1 <= jobs <= 32:
        raise SonifyError("fast-tts jobs phải là số nguyên từ 1 đến 32.")
    return jobs


def model_path(voice: str, voice_directory: Path | None = None) -> Path:
    if voice.endswith(".onnx"):
        path = Path(voice).expanduser()
    else:
        if voice_directory is None:
            raise SonifyError("Chưa cấu hình thư mục giọng Piper.")
        path = voice_directory / f"{voice}.onnx"
    config = Path(f"{path}.json")
    if not path.is_file() or not config.is_file():
        raise SonifyError(
            f"Chưa có giọng Piper {voice}. Chạy: sonify --download-voice {voice}"
        )
    return path


@lru_cache(maxsize=2)
def load_voice(path: Path):
    from piper import PiperVoice

    return PiperVoice.load(str(path))


def synthesize_piper(
    value: str, voice: str, audio: Path, voice_directory: Path | None = None
) -> None:
    model = load_voice(model_path(voice, voice_directory))
    with wave.open(str(audio), "wb") as output:
        model.synthesize_wav(value, output)


def synthesize_gtts(
    value: str,
    target: str,
    audio: Path,
    cancelled: threading.Event | None = None,
) -> None:
    from gtts import gTTS

    chunks = iter(gTTS(text=value, lang=target, timeout=(5, 15)).stream())
    with audio.open("wb") as output:
        while True:
            if cancelled is not None and cancelled.is_set():
                raise SonifyError("Đã hủy tạo giọng gTTS.")
            try:
                chunk = next(chunks)
            except StopIteration:
                break
            output.write(chunk)
    if audio.stat().st_size == 0:
        raise SonifyError("gTTS không tạo được âm thanh MP3.")


def _fast_tts_binary(configured: str | None) -> str:
    candidate = configured or os.environ.get("SONIFY_FAST_TTS_BIN") or "fast-tts"
    if "/" in candidate or "\\" in candidate:
        path = Path(candidate).expanduser().resolve()
        if path.is_file():
            return str(path)
    elif found := shutil.which(candidate):
        return found
    raise SonifyError(
        f"Không tìm thấy fast-tts: {candidate}. "
        "Dùng --fast-tts-bin hoặc thêm binary vào PATH."
    )


def synthesize_fast_tts(
    value: str,
    language: str,
    audio: Path,
    cancelled: threading.Event | None = None,
    binary: str | None = None,
    jobs: int = DEFAULT_FAST_TTS_JOBS,
) -> None:
    """Create MP3 audio using a cancellable fast-tts process."""
    if cancelled is not None and cancelled.is_set():
        raise SonifyError("Đã hủy tạo giọng fast-tts.")
    with tempfile.TemporaryDirectory(prefix="sonify-tts-", dir=audio.parent) as temp:
        temporary_audio = Path(temp) / "audio.mp3"
        _synthesize_fast_tts(value, language, temporary_audio, cancelled, binary, jobs)
        temporary_audio.replace(audio)


def _synthesize_fast_tts(
    value: str,
    language: str,
    audio: Path,
    cancelled: threading.Event | None,
    binary: str | None,
    jobs: int,
) -> None:
    if cancelled is not None and cancelled.is_set():
        raise SonifyError("Đã hủy tạo giọng fast-tts.")
    jobs = fast_tts_jobs(jobs)
    try:
        timeout = float(os.environ.get("SONIFY_TTS_TIMEOUT", DEFAULT_TIMEOUT))
    except ValueError as exc:
        raise SonifyError("SONIFY_TTS_TIMEOUT phải là số giây dương.") from exc
    if not 0 < timeout < float("inf"):
        raise SonifyError("SONIFY_TTS_TIMEOUT phải là số giây dương.")
    source = audio.with_suffix(".txt")
    # The engine owns normalization and request batching, including paragraphs.
    source.write_text(value, encoding="utf-8")
    command = [
        _fast_tts_binary(binary),
        "--lang",
        language,
        "--jobs",
        str(jobs),
        "--input",
        str(source),
        "--output",
        str(audio),
    ]
    LOGGER.info("engine=fast-tts jobs=%d", jobs)
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        raise SonifyError(f"Không khởi động được fast-tts: {exc}") from exc
    deadline = time.monotonic() + timeout
    try:
        while True:
            if cancelled is not None and cancelled.is_set():
                raise SonifyError("Đã hủy tạo giọng fast-tts.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                LOGGER.error("engine=fast-tts timeout=%.1fs", timeout)
                raise SonifyError(f"fast-tts quá thời gian chờ {timeout:g} giây.")
            try:
                _, stderr = process.communicate(
                    timeout=min(0.1, remaining) if cancelled is not None else remaining
                )
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            stop_process(process)
        if process.stderr is not None:
            process.stderr.close()
    if process.returncode != 0:
        LOGGER.error("engine=fast-tts returncode=%s", process.returncode)
        detail = redact_urls(stderr.decode("utf-8", errors="replace")).strip()[-500:]
        raise SonifyError(f"fast-tts thất bại: {detail or process.returncode}")
    if not audio.is_file() or audio.stat().st_size == 0:
        raise SonifyError("fast-tts không tạo được âm thanh MP3.")


@contextlib.contextmanager
def _output_file(directory: Path, suffix: str) -> Iterator[Path]:
    """Reserve a unique output and remove it if synthesis fails."""
    descriptor, name = tempfile.mkstemp(prefix="sonify-", suffix=suffix, dir=directory)
    os.close(descriptor)
    path = Path(name)
    try:
        yield path
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def synthesize(
    value: str,
    target: str,
    output_dir: Path,
    engine: Engine = DEFAULT_ENGINE,
    voice: str | None = None,
    voice_directory: Path | None = None,
    cancelled: threading.Event | None = None,
    fast_tts_bin: str | None = None,
    fast_tts_jobs: int = DEFAULT_FAST_TTS_JOBS,
) -> Path:
    """Create speech with the selected engine; auto tries gTTS then Piper."""
    LOGGER.info("tts engine=%s characters=%d", engine, len(value))
    with stage("synthesis"):
        engine = engine_from(engine)
        if not value.strip():
            raise SonifyError("Văn bản đầu vào trống.")
        if cancelled is not None and cancelled.is_set():
            raise SonifyError("Đã hủy tạo giọng.")
        if voice and engine != "piper":
            raise SonifyError("--voice chỉ dùng với engine piper.")

        if engine == "fast-tts":
            with _output_file(output_dir, ".mp3") as mp3:
                synthesize_fast_tts(
                    value, target, mp3, cancelled, fast_tts_bin, fast_tts_jobs
                )
            return mp3
        gtts_error: Exception | None = None
        if engine in {"gtts", "auto"}:
            try:
                with _output_file(output_dir, ".mp3") as mp3:
                    synthesize_gtts(value, target, mp3, cancelled)
                return mp3
            except Exception as exc:
                if engine == "gtts":
                    raise
                gtts_error = exc
                LOGGER.warning(
                    "engine=gtts fallback=piper error=%s", type(exc).__name__
                )
        if cancelled is not None and cancelled.is_set():
            raise SonifyError("Đã hủy tạo giọng.")
        try:
            piper_voice = voice or PIPER_VOICES.get(target)
            if not piper_voice:
                raise SonifyError(f"Chưa cấu hình giọng Piper cho ngôn ngữ {target}.")
            with _output_file(output_dir, ".wav") as wav:
                synthesize_piper(value, piper_voice, wav, voice_directory)
            return wav
        except Exception as exc:
            if gtts_error is not None:
                raise SonifyError(f"gTTS lỗi: {gtts_error}; Piper lỗi: {exc}") from exc
            raise
