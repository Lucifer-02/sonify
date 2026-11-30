"""Desktop daemon: serve validated socket requests with one orchestrator."""

import json
import logging
import os
import signal
import socket
import threading
from functools import partial

from ..core import tts
from ..core.errors import SonifyError, user_message
from ..core.instrumentation import LOGGER, log_failure
from ..core.orchestration import Orchestrator
from ..diagnostics import configure_logging
from . import audio, selection, usage
from .ipc import MAX_REQUEST_BYTES, read_all, socket_path, validate_request
from .paths import voice_dir


def status_response(controller: Orchestrator) -> str:
    """Describe the job state, last failure and selection-archive counters."""
    with controller.lock:
        response = controller.state.name.lower()
        error = controller.last_error
    if error is not None:
        response += f"\nlast error: {user_message(error)[:1000]}"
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
        payload = read_all(
            connection, MAX_REQUEST_BYTES, SonifyError("Yêu cầu quá lớn.")
        )
        request = validate_request(json.loads(payload.decode("utf-8")))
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
            connection.sendall(f"error: {user_message(exc)}".encode())
        except OSError:
            pass
        return True


def serve() -> None:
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


if __name__ == "__main__":
    try:
        serve()
    except Exception as exc:
        log_failure("daemon-fatal", exc)
        raise SystemExit(1) from exc
