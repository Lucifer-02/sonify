"""Local diagnostics and bounded, private logs for CLI and daemon runs."""

import fcntl
import importlib.util
import logging
import os
import platform
import shutil
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .core.errors import SonifyError
from .core.instrumentation import LOGGER
from .core.instrumentation import log_failure as log_failure
from .core.instrumentation import playback_error as playback_error
from .core.instrumentation import stage as stage
from .platform.paths import runtime_dir, voice_dir
from .platform.usage import usage_dir


def log_path() -> Path:
    if custom := os.environ.get("SONIFY_LOG_FILE"):
        return Path(custom).expanduser()
    base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    return base / "sonify" / "sonify.log"


class LockedRotatingHandler(RotatingFileHandler):
    """Coordinate rotation and reopen the file across CLI/daemon processes."""

    def emit(self, record: logging.LogRecord) -> None:
        lock_path = f"{self.baseFilename}.lock"
        try:
            descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            with os.fdopen(descriptor, "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if self.stream:
                    self.stream.close()
                    self.stream = None
                super().emit(record)
                os.chmod(self.baseFilename, 0o600)
        except OSError:
            self.handleError(record)

    def _open(self):
        descriptor = os.open(
            self.baseFilename, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600
        )
        return os.fdopen(descriptor, "a", encoding="utf-8")


def configure_logging(debug: bool = False) -> Path | None:
    """Write diagnostic files only when debugging is explicitly enabled."""
    LOGGER.setLevel(logging.DEBUG if debug else logging.CRITICAL + 1)
    LOGGER.propagate = False
    for handler in LOGGER.handlers[:]:
        LOGGER.removeHandler(handler)
        handler.close()
    if not debug:
        LOGGER.addHandler(logging.NullHandler())
        return None
    path = log_path()
    try:
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        handler = LockedRotatingHandler(path, maxBytes=1_000_000, backupCount=3)
    except OSError:
        handler = logging.StreamHandler(sys.stderr)
        path = None
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s pid=%(process)d "
            "thread=%(threadName)s %(message)s"
        )
    )
    LOGGER.addHandler(handler)
    return path


def doctor(fast_tts_bin: str | None = None) -> str:
    """Report local configuration without changing desktop settings or using HTTP."""
    candidate = fast_tts_bin or os.environ.get("SONIFY_FAST_TTS_BIN") or "fast-tts"
    candidate = str(Path(candidate).expanduser())
    resolved = shutil.which(candidate)
    lines = [
        f"Python: {platform.python_version()}",
        f"Executable: {sys.executable}",
        f"Session: {os.environ.get('XDG_SESSION_TYPE', 'unknown')}",
        f"DISPLAY: {os.environ.get('DISPLAY', '(unset)')}",
        f"WAYLAND_DISPLAY: {os.environ.get('WAYLAND_DISPLAY', '(unset)')}",
        f"fast-tts: {resolved or 'MISSING'}",
    ]
    for name in ("mpv", "ffplay", "wl-paste", "xclip", "xsel"):
        lines.append(f"{name}: {shutil.which(name) or 'MISSING'}")
    for module in ("requests", "gtts", "piper", "bs4", "langdetect", "deep_translator"):
        status = "OK" if importlib.util.find_spec(module) else "MISSING"
        lines.append(f"Python module {module}: {status}")
    directory = voice_dir()
    lines.append(f"Piper voice directory: {directory}")
    models = ", ".join(p.name for p in directory.glob("*.onnx")) or "(none)"
    lines.append(f"Piper models: {models}")
    lines.append(f"Log: {log_path()}")
    lines.append(f"Selection archive directory: {usage_dir()}")
    try:
        lines.append(f"Socket: {runtime_dir() / 'control.sock'}")
        from .platform.background import send

        lines.append(f"Daemon: {send({'action': 'status'})}")
    except (OSError, RuntimeError, SonifyError) as exc:
        lines.append(f"Daemon: unavailable ({type(exc).__name__})")
    return "\n".join(lines)
