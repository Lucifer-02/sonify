"""Install the GNOME desktop shortcut."""

import ast
import os
import shlex
import subprocess
import sys
from pathlib import Path

from ..core import tts
from ..core.errors import SonifyError

SHORTCUT_PATH = (
    "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/sonify/"
)
SHORTCUT_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding"
SHORTCUT_LIST_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"


def gsettings(*args: str) -> str:
    try:
        result = subprocess.run(
            ["gsettings", *args], capture_output=True, text=True, check=True
        )
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        raise SonifyError("Không thể cập nhật phím tắt GNOME qua gsettings.") from exc
    return result.stdout.strip()


def install_hotkey(
    binding: str,
    target: str,
    source: str,
    options: tts.TtsOptions,
    speed: float,
    selection_backend: str = "auto",
    *,
    debug: bool = False,
    record_selections: bool = False,
) -> None:
    if "GNOME" not in os.environ.get("XDG_CURRENT_DESKTOP", "").upper():
        raise SonifyError(
            "Tự cài phím tắt chỉ hỗ trợ GNOME; xem README để cài thủ công."
        )
    shortcut = [str(Path(sys.argv[0]).resolve()), "--toggle", "--to", target]
    if debug:
        shortcut.append("--debug")
    if record_selections:
        shortcut.append("--record-selections")
    if options.engine != tts.DEFAULT_ENGINE:
        shortcut.extend(["--tts-engine", options.engine])
    if speed != tts.DEFAULT_SPEED:
        shortcut.extend(["--speed", str(speed)])
    if source != "auto":
        shortcut.extend(["--from", source])
    if options.voice:
        shortcut.extend(["--voice", options.voice])
    if selection_backend != "auto":
        shortcut.extend(["--selection-backend", selection_backend])
    # GNOME does not load the shell profile, so keep the engines' settings.
    if options.settings:
        assignments = [f"{name}={value}" for name, value in options.settings.items()]
        shortcut = ["env", *assignments, *shortcut]
    command = shlex.join(shortcut)
    raw_paths = gsettings("get", SHORTCUT_LIST_SCHEMA, "custom-keybindings")
    # GVariant annotates empty string arrays as @as [].
    try:
        paths = ast.literal_eval(raw_paths.removeprefix("@as "))
    except (SyntaxError, ValueError) as exc:
        raise SonifyError("Không đọc được danh sách phím tắt GNOME.") from exc
    if not isinstance(paths, list) or any(not isinstance(p, str) for p in paths):
        raise SonifyError("Danh sách phím tắt GNOME không hợp lệ.")
    schema = f"{SHORTCUT_SCHEMA}:{SHORTCUT_PATH}"
    gsettings("set", schema, "name", "Sonify: dịch và đọc văn bản")
    gsettings("set", schema, "command", command)
    gsettings("set", schema, "binding", binding)
    if SHORTCUT_PATH not in paths:
        gsettings(
            "set",
            SHORTCUT_LIST_SCHEMA,
            "custom-keybindings",
            repr([*paths, SHORTCUT_PATH]),
        )
    print(f"Đã cài phím tắt {binding}: {command}")
