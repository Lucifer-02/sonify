"""Download Piper voice files to the user data directory."""

import subprocess
import sys

from ..core import tts
from ..core.errors import SonifyError
from .paths import voice_dir


def download_voice(voice: str) -> None:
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
