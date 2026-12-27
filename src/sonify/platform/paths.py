"""Locations used by the desktop integration."""

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from ..core.errors import SonifyError


def voice_dir(settings: Mapping[str, str] = os.environ) -> Path:
    if custom := settings.get("SONIFY_VOICE_DIR"):
        return Path(custom).expanduser()
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return data_home / "sonify" / "voices"


def runtime_dir() -> Path:
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())
    path = base / f"sonify-{os.getuid()}"
    path.mkdir(mode=0o700, exist_ok=True)
    if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise SonifyError(f"Thư mục chạy nền không an toàn: {path}")
    return path
