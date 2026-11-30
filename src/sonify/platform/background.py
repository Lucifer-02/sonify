"""Validated Unix socket control and bounded desktop daemon startup."""

import fcntl
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, cast

from ..core import tts
from ..core.errors import SonifyError, TranslationError
from ..core.instrumentation import LOGGER, log_failure
from ..core.processes import stop_process
from ..diagnostics import configure_logging
from . import audio, selection, usage
from .paths import runtime_dir, voice_dir

if TYPE_CHECKING:
    from ..core.orchestration import Orchestrator

# Every hotkey press runs a short-lived client through send(). Only serve()
# imports the orchestration and translation stack (requests, urllib3).

MAX_REQUEST_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 65_536
STARTUP_TIMEOUT = 5.0


def socket_path() -> Path:
    return runtime_dir() / "control.sock"


def validate_request(value: object) -> dict[str, str | None]:
    """Reject malformed IPC before it reaches the job worker."""
    if not isinstance(value, dict):
        raise SonifyError("Yêu cầu phải là JSON object.")
    allowed = {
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
    if any(not isinstance(key, str) or key not in allowed for key in value):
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
    if (request.get("selection_backend") or "auto") not in selection.BACKENDS:
        raise SonifyError("Nguồn lấy văn bản không hợp lệ.")
    if request.get("text") is not None and not (request["text"] or "").strip():
        raise SonifyError("Văn bản đầu vào trống.")
    if request.get("debug") not in {None, "0", "1"}:
        raise SonifyError("Debug phải là 0 hoặc 1.")
    if request.get("record_selections") not in {None, "0", "1"}:
        raise SonifyError("Record selections phải là 0 hoặc 1.")
    return request


def status_response(controller: Orchestrator) -> str:
    """Describe the job state, last failure and selection-archive counters."""
    with controller.lock:
        response = controller.state.name.lower()
        error = controller.last_error
    if error is not None:
        # Only user-facing messages are shown; other exceptions may hold URLs.
        detail = (
            str(error)
            if isinstance(error, (SonifyError, TranslationError))
            else type(error).__name__
        )
        response += f"\nlast error: {detail[:1000]}"
    recording = usage.stats()
    if recording is not None:
        response += (
            f"\nselections: enabled={int(recording.enabled)}"
            f" pending={recording.pending} written={recording.written}"
            f" dropped={recording.dropped} failed={recording.failed}"
        )
    return response


def handle_connection(connection: socket.socket, controller: Orchestrator) -> bool:
    """Handle one client; malformed or disconnected clients do not kill the daemon."""
    try:
        connection.settimeout(3)
        chunks = []
        size = 0
        while chunk := connection.recv(8192):
            size += len(chunk)
            if size > MAX_REQUEST_BYTES:
                raise SonifyError("Yêu cầu quá lớn.")
            chunks.append(chunk)
        request = validate_request(json.loads(b"".join(chunks).decode("utf-8")))
        if request.get("debug") is not None:
            debug = request["debug"] == "1"
            if debug != LOGGER.isEnabledFor(logging.DEBUG):
                configure_logging(debug)
        action = request["action"]
        LOGGER.info("daemon action=%s", action)
        if action == "toggle":
            if request.get("record_selections") is not None:
                usage.configure(request["record_selections"] == "1")
            response = controller.toggle(request)
        elif action == "stop":
            controller.stop()
            response = "daemon stopped"
        else:
            response = status_response(controller)
        try:
            connection.sendall(response.encode("utf-8"))
        except OSError as exc:
            log_failure("daemon-response", exc)
        return action != "stop"
    except Exception as exc:
        log_failure("daemon-request", exc)
        try:
            # Never echo arbitrary incoming JSON or HTTP exception URLs.
            detail = str(exc) if isinstance(exc, SonifyError) else type(exc).__name__
            connection.sendall(f"error: {detail}".encode())
        except OSError:
            pass
        return True


def serve() -> None:
    from ..core.orchestration import Orchestrator

    configure_logging(os.environ.get("SONIFY_DEBUG") == "1")
    usage.configure(os.environ.get("SONIFY_RECORD_SELECTIONS") == "1")
    path = socket_path()
    controller = Orchestrator(
        selection.selected_text,
        partial(tts.synthesize, voice_directory=voice_dir()),
        audio.start_playback,
    )
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    bound = False
    stopping = threading.Event()
    previous_signals = {}
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGINT):
            previous_signals[signum] = signal.signal(
                signum, lambda *_args: stopping.set()
            )
    try:
        server.bind(str(path))
        bound = True
        os.chmod(path, 0o600)
        server.listen(8)
        server.settimeout(0.5)
        LOGGER.info("daemon ready")
        while not stopping.is_set():
            try:
                connection, _ = server.accept()
            except TimeoutError:
                continue
            with connection:
                if not handle_connection(connection, controller):
                    break
    finally:
        controller.shutdown()
        usage.shutdown()
        server.close()
        if bound:
            path.unlink(missing_ok=True)
        for signum, previous in previous_signals.items():
            signal.signal(signum, previous)
        LOGGER.info("daemon stopped")


def _receive_response(client: socket.socket) -> str:
    """Read until the daemon closes the connection; one recv may be partial."""
    chunks = []
    size = 0
    while chunk := client.recv(8192):
        size += len(chunk)
        if size > MAX_RESPONSE_BYTES:
            raise ConnectionError("response too large")
        chunks.append(chunk)
    return b"".join(chunks).decode("utf-8")


def send(request: dict[str, str | None]) -> str:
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
                response = _receive_response(client)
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


if __name__ == "__main__":
    try:
        serve()
    except Exception as exc:
        log_failure("daemon-fatal", exc)
        raise SystemExit(1) from exc
