"""Create speech through one interface shared by every TTS engine.

Callers choose an engine and, where supported, a voice with ``TtsOptions``.
Settings that only make sense for one engine come from environment variables (see
``ENGINE_SETTINGS``). Callers carry them as one opaque ``settings`` value.
"""

import contextlib
import itertools
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self, get_args

from .errors import SonifyError, user_message
from .instrumentation import LOGGER, log_failure, stage
from .processes import stop_process

# Called with a file that can be played already, while speech is still added to it.
OnStart = Callable[[Path], None]
Engine = Literal["fast-tts", "gtts", "offline-tts", "piper", "auto"]
ENGINES: tuple[Engine, ...] = get_args(Engine)
DEFAULT_ENGINE: Engine = "auto"
# "auto" uses the online engine and switches to the offline one when it fails.
ONLINE_ENGINE: Engine = "fast-tts"
OFFLINE_ENGINE: Engine = "offline-tts"
DEFAULT_SPEED = 2.0
DEFAULT_TIMEOUT = 180.0
# fast-tts retries for over 100 s when packets are dropped. 25,000 characters took
# 6 s (2026-12), so "auto" gives up much earlier.
AUTO_ONLINE_TIMEOUT = 15.0
DEFAULT_FAST_TTS_JOBS = 8
# WAV length used while the final one is unknown; players then read to the end.
UNKNOWN_WAV_BYTES = 0xFFFFFFFF - 36
# Longest wait for another job to finish with an engine kept in memory.
MODEL_WAIT = 10.0

PIPER_VOICES = {
    "vi": "vi_VN-vais1000-medium",
    "en": "en_US-lessac-medium",
}
# offline-tts needs a region where it has several; others match by prefix.
OFFLINE_TTS_LANGUAGES = {"en": "en-us"}
# Default speakers; other languages use the first one offline-tts lists.
OFFLINE_TTS_VOICES = {"vi": "vic"}
_piper_lock = threading.Lock()
_offline_tts_lock = threading.Lock()


def engine_from(value: str | None) -> Engine:
    if value is None or value in ENGINES:
        return value or DEFAULT_ENGINE
    raise SonifyError(f"Engine TTS không hợp lệ: {value}")


def fast_tts_jobs(value: int | str) -> int:
    """Validate the concurrency limit supported by fast-tts."""
    try:
        jobs = int(value)
    except ValueError:
        jobs = 0
    if not 1 <= jobs <= 32:
        raise SonifyError("SONIFY_FAST_TTS_JOBS phải là số nguyên từ 1 đến 32.")
    return jobs


def _fast_tts_timeout(value: float | str) -> float:
    try:
        timeout = float(value)
    except ValueError as exc:
        raise SonifyError("SONIFY_TTS_TIMEOUT phải là số giây dương.") from exc
    if not 0 < timeout < float("inf"):
        raise SonifyError("SONIFY_TTS_TIMEOUT phải là số giây dương.")
    return timeout


def _absolute_path(value: str) -> str:
    return os.path.abspath(Path(value).expanduser())


def _command(value: str) -> str:
    """Keep a bare name for PATH lookup; make any other path absolute."""
    return _absolute_path(value) if os.sep in value else value


# Engine-specific environment variables. Each function validates a value and makes
# it independent of the working directory, so it can be sent to the daemon.
ENGINE_SETTINGS: dict[str, Callable[[str], object]] = {
    "SONIFY_FAST_TTS_BIN": _command,
    "SONIFY_FAST_TTS_JOBS": fast_tts_jobs,
    "SONIFY_TTS_TIMEOUT": _fast_tts_timeout,
    "SONIFY_VOICE_DIR": _absolute_path,
}


def engine_settings(values: Mapping[str, str]) -> dict[str, str]:
    """Pick and validate the engine settings present in ``values``."""
    return {
        name: str(normalize(values[name]))
        for name, normalize in ENGINE_SETTINGS.items()
        if values.get(name)
    }


def _settings_from_json(value: str) -> dict[str, str]:
    try:
        settings = json.loads(value)
    except ValueError as exc:
        raise SonifyError("Cấu hình engine không phải JSON hợp lệ.") from exc
    if not isinstance(settings, dict) or any(
        name not in ENGINE_SETTINGS or not isinstance(item, str)
        for name, item in settings.items()
    ):
        raise SonifyError("Cấu hình engine không hợp lệ.")
    return engine_settings(settings)


@dataclass(frozen=True)
class TtsOptions:
    """Validated speech options shared by every engine.

    ``voice`` and ``voice_directory`` only apply to engines with voice selection.
    """

    engine: Engine = DEFAULT_ENGINE
    voice: str | None = None
    voice_directory: Path | None = None
    settings: Mapping[str, str] = field(
        default_factory=lambda: engine_settings(os.environ)
    )

    def __post_init__(self) -> None:
        engine = engine_from(self.engine)
        if self.voice and (engine == "auto" or not BACKENDS[engine].selects_voice):
            raise SonifyError(f"Engine {engine} không hỗ trợ chọn giọng.")

    @classmethod
    def from_request(cls, request: Mapping[str, str | None]) -> Self:
        """Read the options carried by a daemon request."""
        engine = engine_from(request.get("tts_engine"))
        voice = request.get("voice")
        settings = request.get("tts_settings")
        if settings is None:
            return cls(engine, voice)
        return cls(engine, voice, settings=_settings_from_json(settings))

    def to_request(self) -> dict[str, str | None]:
        """Return the request fields read by ``from_request``."""
        return {
            "tts_engine": self.engine,
            "voice": self.voice,
            "tts_settings": json.dumps(dict(self.settings)),
        }


def _raise_if_cancelled(cancelled: threading.Event | None) -> None:
    if cancelled is not None and cancelled.is_set():
        raise SonifyError("Đã hủy tạo giọng.")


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
            f"Chưa có giọng Piper {voice}. "
            f"Chạy: sonify --tts-engine piper --download-voice {voice}"
        )
    return path


@lru_cache(maxsize=2)
def load_voice(path: Path):
    from piper import PiperVoice

    return PiperVoice.load(str(path))


@contextlib.contextmanager
def _exclusive(
    engine: Engine, lock: threading.Lock, cancelled: threading.Event | None
) -> Iterator[None]:
    """Lend a shared model to one job at a time, waiting a bounded time."""
    deadline = time.monotonic() + MODEL_WAIT
    while not lock.acquire(timeout=0.1):
        _raise_if_cancelled(cancelled)
        if time.monotonic() >= deadline:
            raise SonifyError(f"{engine} vẫn đang xử lý tác vụ cũ; hãy thử lại sau.")
    try:
        _raise_if_cancelled(cancelled)
        yield
    finally:
        lock.release()


@contextlib.contextmanager
def _stop_on_cancel(
    stop: Callable[[], None], cancelled: threading.Event | None
) -> Iterator[None]:
    """Call ``stop`` from another thread on cancellation, to unblock this one."""
    if cancelled is None:
        yield
        return
    finished = threading.Event()

    def watch() -> None:
        while not finished.wait(0.1):
            if cancelled.is_set():
                stop()

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        yield
    finally:
        # Never let a late stop reach the next job.
        finished.set()
        watcher.join()


@lru_cache(maxsize=1)
def load_offline_tts():
    """Return the shared engine; its process starts on the first request."""
    from offline_tts import TTS

    return TTS()


def offline_tts_language(language: str) -> str:
    return OFFLINE_TTS_LANGUAGES.get(language.lower(), language)


def synthesize_offline_tts(
    text: str,
    language: str,
    audio: Path,
    options: TtsOptions,
    cancelled: threading.Event | None = None,
    on_start: OnStart | None = None,
) -> None:
    """Create WAV audio offline; cancelling stops the engine process at once."""
    from offline_tts import SAMPLE_RATE, TTSError

    speech = load_offline_tts()
    voice = options.voice or OFFLINE_TTS_VOICES.get(language.lower())
    with (
        _exclusive("offline-tts", _offline_tts_lock, cancelled),
        _stop_on_cancel(speech.close, cancelled),
        audio.open("wb") as file,
        wave.open(file, "wb") as output,
    ):
        output.setframerate(SAMPLE_RATE)
        output.setsampwidth(2)
        output.setnchannels(1)
        # Closing the file replaces this with the real length.
        output.setnframes(UNKNOWN_WAV_BYTES // 2)
        try:
            for pcm in speech.stream(
                text, lang=offline_tts_language(language), speaker=voice
            ):
                _raise_if_cancelled(cancelled)
                output.writeframesraw(pcm)
                file.flush()
                if pcm and on_start is not None:
                    on_start(audio)
                    on_start = None
        except TTSError as exc:
            _raise_if_cancelled(cancelled)
            raise SonifyError(f"offline-tts thất bại: {exc}") from exc
        if output.getnframes() == 0:
            raise SonifyError("offline-tts không tạo được âm thanh.")


def synthesize_piper(
    text: str,
    language: str,
    audio: Path,
    options: TtsOptions,
    cancelled: threading.Event | None = None,
    on_start: OnStart | None = None,
) -> None:
    """Create WAV audio offline; cancellation is checked between sentences."""
    voice = options.voice or PIPER_VOICES.get(language)
    if not voice:
        raise SonifyError(f"Chưa cấu hình giọng Piper cho ngôn ngữ {language}.")
    path = model_path(voice, options.voice_directory)
    with _exclusive("piper", _piper_lock, cancelled):
        sentences = iter(load_voice(path).synthesize(text))
        first = next(sentences, None)
        if first is None:
            return  # The shared check reports the empty output.
        with wave.open(str(audio), "wb") as output:
            output.setframerate(first.sample_rate)
            output.setsampwidth(first.sample_width)
            output.setnchannels(first.sample_channels)
            for sentence in itertools.chain([first], sentences):
                _raise_if_cancelled(cancelled)
                output.writeframes(sentence.audio_int16_bytes)


def synthesize_gtts(
    text: str,
    language: str,
    audio: Path,
    options: TtsOptions,
    cancelled: threading.Event | None = None,
    on_start: OnStart | None = None,
) -> None:
    """Create MP3 audio online; cancellation is checked between chunks."""
    from gtts import gTTS, gTTSError

    try:
        speech = gTTS(text=text, lang=language, timeout=(5, 15))
    except ValueError as exc:
        raise SonifyError(f"gTTS không hỗ trợ ngôn ngữ {language}.") from exc
    try:
        with audio.open("wb") as output:
            for chunk in speech.stream():
                output.write(chunk)
                _raise_if_cancelled(cancelled)
    except gTTSError as exc:
        # gTTS describes the HTTP status only, never the text or URL.
        raise SonifyError(f"gTTS thất bại: {exc}") from exc


def fast_tts_binary(settings: Mapping[str, str]) -> str:
    """Locate the executable from SONIFY_FAST_TTS_BIN or PATH."""
    candidate = settings.get("SONIFY_FAST_TTS_BIN") or "fast-tts"
    if found := shutil.which(Path(candidate).expanduser()):
        return os.path.abspath(found)
    raise SonifyError(
        f"Không tìm thấy fast-tts: {candidate}. "
        "Đặt SONIFY_FAST_TTS_BIN hoặc thêm binary vào PATH."
    )


def synthesize_fast_tts(
    text: str,
    language: str,
    audio: Path,
    options: TtsOptions,
    cancelled: threading.Event | None = None,
    on_start: OnStart | None = None,
) -> None:
    """Create MP3 audio online using a cancellable fast-tts process."""
    settings = options.settings
    jobs = fast_tts_jobs(settings.get("SONIFY_FAST_TTS_JOBS", DEFAULT_FAST_TTS_JOBS))
    timeout = _fast_tts_timeout(settings.get("SONIFY_TTS_TIMEOUT", DEFAULT_TIMEOUT))
    binary = fast_tts_binary(settings)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", newline="", suffix=".txt", dir=audio.parent
    ) as source:
        # The engine owns normalization and request batching, including paragraphs.
        source.write(text)
        source.flush()
        LOGGER.info("engine=fast-tts jobs=%d", jobs)
        _run_fast_tts(
            [
                binary,
                "--lang",
                language,
                "--jobs",
                str(jobs),
                "--input",
                source.name,
                "--output",
                str(audio),
            ],
            timeout,
            cancelled,
        )


def _run_fast_tts(
    command: list[str], timeout: float, cancelled: threading.Event | None
) -> None:
    """Run the command, killing and reaping it on timeout or cancellation."""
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
            _raise_if_cancelled(cancelled)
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
        detail = stderr.decode("utf-8", errors="replace").strip()[-500:]
        raise SonifyError(f"fast-tts thất bại: {detail or process.returncode}")


@dataclass(frozen=True)
class Backend:
    """One concrete engine: everything the shared code needs to know about it.

    An engine whose unfinished output is playable calls ``OnStart`` once, after
    writing the first audio. Other engines ignore it.
    """

    synthesize: Callable[
        [str, str, Path, TtsOptions, threading.Event | None, OnStart | None],
        None,
    ]
    suffix: str
    selects_voice: bool = False


# "auto" is a policy over these engines, not an engine itself.
BACKENDS: dict[Engine, Backend] = {
    "fast-tts": Backend(synthesize_fast_tts, ".mp3"),
    "gtts": Backend(synthesize_gtts, ".mp3"),
    "offline-tts": Backend(synthesize_offline_tts, ".wav", selects_voice=True),
    "piper": Backend(synthesize_piper, ".wav", selects_voice=True),
}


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


def _run_engine(
    engine: Engine,
    text: str,
    language: str,
    output_dir: Path,
    options: TtsOptions,
    cancelled: threading.Event | None,
    on_start: OnStart | None = None,
) -> Path:
    """Give every engine the same cancellation, output and error behavior."""
    backend = BACKENDS[engine]
    with _output_file(output_dir, backend.suffix) as audio:
        try:
            backend.synthesize(text, language, audio, options, cancelled, on_start)
        except SonifyError:
            raise
        except Exception as exc:
            log_failure(f"engine-{engine}", exc)
            raise SonifyError(f"{engine} thất bại: {user_message(exc)}") from exc
        _raise_if_cancelled(cancelled)
        if audio.stat().st_size == 0:
            raise SonifyError(f"{engine} không tạo được âm thanh.")
    return audio


def synthesize(
    text: str,
    language: str,
    output_dir: Path,
    options: TtsOptions,
    *,
    cancelled: threading.Event | None = None,
    on_start: OnStart | None = None,
) -> Path:
    """Create an audio file, raising ``SonifyError`` on failure or cancellation.

    ``auto`` tries ``ONLINE_ENGINE``, then ``OFFLINE_ENGINE``. ``on_start`` may be
    called before this returns, with a file that is playable but still growing.
    """
    LOGGER.info("tts engine=%s characters=%d", options.engine, len(text))
    with stage("synthesis"):
        if not text.strip():
            raise SonifyError("Văn bản đầu vào trống.")
        _raise_if_cancelled(cancelled)
        if options.engine != "auto":
            return _run_engine(
                options.engine,
                text,
                language,
                output_dir,
                options,
                cancelled,
                on_start,
            )
        online_options = replace(
            options,
            settings={"SONIFY_TTS_TIMEOUT": str(AUTO_ONLINE_TIMEOUT)}
            | dict(options.settings),
        )
        try:
            # Without on_start: once speech is heard, it is too late to fall back.
            return _run_engine(
                ONLINE_ENGINE, text, language, output_dir, online_options, cancelled
            )
        except SonifyError as exc:
            _raise_if_cancelled(cancelled)
            online_error = exc
            LOGGER.warning("engine=%s fallback=%s", ONLINE_ENGINE, OFFLINE_ENGINE)
        try:
            return _run_engine(
                OFFLINE_ENGINE,
                text,
                language,
                output_dir,
                options,
                cancelled,
                on_start,
            )
        except SonifyError as exc:
            _raise_if_cancelled(cancelled)
            raise SonifyError(f"{online_error}; {exc}") from exc
