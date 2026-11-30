"""Unix socket protocol and the lightweight client used by every hotkey press.

This module must stay cheap to import: it never loads the daemon side
(orchestration, translation, HTTP libraries). ``background`` owns the server.
"""

import fcntl
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import cast

from ..core import tts
from ..core.errors import SonifyError
from ..core.instrumentation import LOGGER
from ..core.processes import stop_process
from .paths import runtime_dir
from .selection import BACKENDS

MAX_REQUEST_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 65_536
STARTUP_TIMEOUT = 5.0
_ALLOWED_FIELDS = {
    "action",
    "target",
    "source",
    "text",
    "voice",
    "tts_engine",
    "speed",
    "selection_backend",
    "fast_tts_bin",
    "fast_tts_jobs",
    "debug",
    "record_selections",
}


def socket_path() -> Path:
    return runtime_dir() / "control.sock"


def read_all(connection: socket.socket, limit: int, too_large: Exception) -> bytes:
    """Read until the peer shuts down writing; one recv() may be partial."""
    data = bytearray()
    while chunk := connection.recv(8192):
        data += chunk
        if len(data) > limit:
            raise too_large
    return bytes(data)


def validate_request(value: object) -> dict[str, str | None]:
    """Reject malformed IPC before it reaches the job worker."""
    if not isinstance(value, dict):
        raise SonifyError("Yêu cầu phải là JSON object.")
    if any(not isinstance(key, str) or key not in _ALLOWED_FIELDS for key in value):
        raise SonifyError("Yêu cầu chứa trường không được hỗ trợ; cập nhật CLI/daemon.")
    if any(item is not None and not isinstance(item, str) for item in value.values()):
        raise SonifyError("Các trường yêu cầu phải là chuỗi hoặc null.")
    request = cast(dict[str, str | None], dict(value))
    action = request.get("action")
    if action not in {"toggle", "stop", "status"}:
        raise SonifyError("Action không hợp lệ.")
    if action != "toggle":
        return request
    for key, default in (("target", "vi"), ("source", "auto"), ("speed", "2.0")):
        if request.get(key) is None:
            request[key] = default
    if not request["target"] or not request["source"]:
        raise SonifyError("Mã ngôn ngữ không được trống.")
    try:
        speed = float(request["speed"] or "")
    except ValueError as exc:
        raise SonifyError("Tốc độ phát không hợp lệ.") from exc
    if not 0.5 <= speed <= 2.0:
        raise SonifyError("Tốc độ phát phải từ 0.5 đến 2.0.")
    jobs = request.get("fast_tts_jobs")
    request["fast_tts_jobs"] = str(
        tts.fast_tts_jobs(tts.DEFAULT_FAST_TTS_JOBS if jobs is None else jobs)
    )
    engine = tts.engine_from(request.get("tts_engine"))
    if request.get("voice") and engine != "piper":
        raise SonifyError("--voice chỉ dùng với engine piper.")
    if (request.get("selection_backend") or "auto") not in BACKENDS:
        raise SonifyError("Nguồn lấy văn bản không hợp lệ.")
    if request.get("text") is not None and not (request["text"] or "").strip():
        raise SonifyError("Văn bản đầu vào trống.")
    if request.get("debug") not in {None, "0", "1"}:
        raise SonifyError("Debug phải là 0 hoặc 1.")
    if request.get("record_selections") not in {None, "0", "1"}:
        raise SonifyError("Record selections phải là 0 hoặc 1.")
    return request


def send(request: dict[str, str | None]) -> str:
    """Deliver one request, starting the daemon first when it is not running."""
    request = validate_request(request)
    payload = json.dumps(request).encode("utf-8")
    if len(payload) > MAX_REQUEST_BYTES:
        raise SonifyError("Yêu cầu quá lớn.")
    path = socket_path()

    def connect() -> str:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect(str(path))
            try:
                client.sendall(payload)
                client.shutdown(socket.SHUT_WR)
                response = read_all(
                    client, MAX_RESPONSE_BYTES, ConnectionError("response too large")
                ).decode("utf-8")
                if not response:
                    raise ConnectionResetError("empty response")
            except (OSError, UnicodeError) as exc:
                # A toggle may already have executed. Never replay it or unlink
                # a live daemon's socket when only its response was lost.
                raise SonifyError(
                    "Daemon không trả lời; tác vụ có thể đã chạy. "
                    "Kiểm tra --status, --doctor và log trước khi thử lại."
                ) from exc
            if response.startswith("error:"):
                raise SonifyError(response)
            return response

    lock_path = runtime_dir() / "startup.lock"
    with lock_path.open("a") as lock_file:
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while True:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise SonifyError(
                        "Hết thời gian chờ khóa khởi động daemon."
                    ) from None
                time.sleep(0.05)
        try:
            response = connect()
            if request["action"] == "stop":
                deadline = time.monotonic() + STARTUP_TIMEOUT
                while path.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
            return response
        except FileNotFoundError, ConnectionRefusedError:
            if request["action"] == "stop":
                return "daemon already stopped"
            if request["action"] == "status":
                return "stopped"
        except TimeoutError as exc:
            raise SonifyError(
                "Daemon không phản hồi; kiểm tra --doctor và log."
            ) from exc
        if path.exists():
            path.unlink()
        environment = dict(os.environ)
        if request.get("debug") == "1":
            environment["SONIFY_DEBUG"] = "1"
        process = subprocess.Popen(
            [sys.executable, "-m", "sonify.platform.background"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=environment,
        )
        LOGGER.info("daemon spawned pid=%d", process.pid)
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise SonifyError(
                    "Không khởi động được daemon; kiểm tra --doctor và log."
                )
            try:
                return connect()
            except FileNotFoundError, ConnectionRefusedError:
                time.sleep(0.05)
        stop_process(process)
        raise SonifyError("Daemon khởi động quá lâu; kiểm tra --doctor và log.")
