"""Download voices for the offline engines."""

import logging
import subprocess
import sys

from ..core import tts
from ..core.errors import SonifyError
from .paths import voice_dir


def download_voice(engine: tts.Engine, language: str, voice: str = "") -> None:
    """Download a voice, by default for the default offline engine."""
    if engine == "piper":
        name = voice or tts.PIPER_VOICES.get(language)
        if not name:
            raise SonifyError(f"Hãy chỉ rõ tên giọng Piper cho ngôn ngữ {language}.")
        download_piper_voice(name)
        print(f"Đã tải giọng {name} vào {voice_dir()}")
    else:
        download_offline_tts_voice(language, voice)
        print(f"Đã tải giọng offline-tts cho ngôn ngữ {language}.")


def download_offline_tts_voice(language: str, speaker: str = "") -> None:
    from offline_tts import TTS, TTSError

    # The library reports download progress through its logger.
    logger = logging.getLogger("offline_tts")
    handler = logging.StreamHandler(sys.stderr)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        with TTS() as speech:
            speech.load(
                lang=tts.offline_tts_language(language), speaker=speaker or None
            )
    except TTSError as exc:
        raise SonifyError(f"Không tải được giọng offline-tts: {exc}") from exc
    finally:
        logger.removeHandler(handler)


def download_piper_voice(voice: str) -> None:
    if "/" in voice or "\\" in voice or voice.endswith(".onnx"):
        raise SonifyError("Dùng tên giọng Piper, ví dụ vi_VN-vais1000-medium.")
    destination = voice_dir()
    destination.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "piper.download_voices",
                "--data-dir",
                str(destination),
                voice,
            ],
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        raise SonifyError(
            f"Không tải được giọng Piper {voice} (mã thoát {exc.returncode}). "
            "Kiểm tra tên giọng và kết nối mạng."
        ) from exc
    tts.model_path(voice, destination)
