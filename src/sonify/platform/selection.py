"""Read highlighted text from an X11 or Wayland primary selection."""

import os
import shutil
import subprocess

from ..core.errors import SonifyError
from ..core.instrumentation import LOGGER
from .usage import record_selection

BACKENDS = ("auto", "wl-paste", "xclip", "xsel")
COMMANDS = {
    "wl-paste": ["wl-paste", "--primary", "--no-newline"],
    "xclip": ["xclip", "-selection", "primary", "-out"],
    "xsel": ["xsel", "--primary", "--output"],
}


def _choose_backend(backend: str) -> str:
    if backend not in BACKENDS:
        raise SonifyError(f"Nguồn lấy văn bản không hợp lệ: {backend}")
    wayland = bool(os.environ.get("WAYLAND_DISPLAY")) or (
        os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
    )
    x11 = bool(os.environ.get("DISPLAY"))
    if backend == "auto":
        if wayland:
            backend = "wl-paste"
        elif x11:
            backend = "xclip" if shutil.which("xclip") else "xsel"
        else:
            raise SonifyError("Không tìm thấy phiên Wayland hoặc X11.")
    if backend == "wl-paste" and not wayland:
        raise SonifyError("Không tìm thấy phiên Wayland để dùng wl-paste.")
    if backend in {"xclip", "xsel"} and not x11:
        raise SonifyError("Không tìm thấy X11 DISPLAY để dùng xclip hoặc xsel.")
    if not shutil.which(backend):
        raise SonifyError(f"Thiếu {backend}. Hãy cài gói {backend} của hệ điều hành.")
    return backend


def selected_text(backend: str = "auto") -> str:
    """Read the primary selection without changing the regular clipboard."""
    chosen = _choose_backend(backend)
    LOGGER.info("selection backend=%s", chosen)
    try:
        result = subprocess.run(
            COMMANDS[chosen],
            capture_output=True,
            # Selections may hold bytes from any application; never fail on them.
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        if chosen == "wl-paste":
            raise SonifyError(
                "Không đọc được primary selection trên Wayland. "
                "Kiểm tra compositor và ứng dụng có hỗ trợ vùng chọn này."
            ) from exc
        raise SonifyError(f"Không đọc được đoạn đang bôi đen bằng {chosen}.") from exc
    value = result.stdout.strip()
    if not value:
        raise SonifyError("Hãy bôi đen một đoạn văn bản trước khi bấm phím tắt.")
    record_selection(value, chosen)
    return value
