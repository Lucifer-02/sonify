"""Exercise failures and recovery with local sockets and real child processes."""

import contextlib
import io
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from sonify import cli, diagnostics
from sonify.core import instrumentation, translator, tts
from sonify.core.errors import SonifyError
from sonify.core.orchestration import Job, Orchestrator, State
from sonify.core.processes import stop_process
from sonify.core.result import Err, Ok
from sonify.platform import audio, background


class RequestTests(unittest.TestCase):
    def test_status_reports_job_failure_without_debug_logging(self):
        for failure, expected in (
            (translator.TranslationError("request", "Mất kết nối"), "Mất kết nối"),
            (SonifyError("Không tìm thấy fast-tts"), "Không tìm thấy fast-tts"),
            (RuntimeError("private text"), "RuntimeError"),
            (SonifyError("ệ" * 5000), "ệ" * 1000),
        ):
            with self.subTest(failure=type(failure).__name__):
                diagnostics.configure_logging(False)
                synthesize = Mock()
                machine = Orchestrator(Mock(), synthesize, Mock())
                machine.current = Job()
                machine.state = State.EXTRACTING
                result = Ok("Xin chào")
                if isinstance(failure, translator.TranslationError):
                    result = Err(failure)
                else:
                    synthesize.side_effect = failure
                with patch.object(translator, "translate", return_value=result):
                    machine._run(
                        machine.current,
                        {"text": "Hello", "target": "vi", "source": "en"},
                    )
                connection = Mock()
                connection.recv.side_effect = [b'{"action":"status"}', b""]
                self.assertTrue(background.handle_connection(connection, machine))
                connection.sendall.assert_called_once_with(
                    f"idle\nlast error: {expected}".encode()
                )
                self.assertLess(len(connection.sendall.call_args.args[0]), 8192)

    def test_unexpected_job_error_does_not_kill_control_server(self):
        controller = Mock()
        controller.toggle.side_effect = RuntimeError("worker failed")
        connection = Mock()
        connection.recv.side_effect = [b'{"action":"toggle"}', b""]
        self.assertTrue(background.handle_connection(connection, controller))
        connection.sendall.assert_called_once_with(b"error: RuntimeError")

    def test_malformed_requests_are_rejected(self):
        for value in (
            None,
            [],
            7,
            "toggle",
            {"action": "toggle", "speed": True},
            {"action": "toggle", "speed": "nan"},
            {"action": "toggle", "speed": "inf"},
            {"action": "toggle", "tts_engine": "unknown"},
            {"action": "toggle", "text": "  "},
            {"action": "toggle", "voice": "custom"},
            {"action": "toggle", "tts_provider": "online"},
            {"action": "toggle", "record_selections": "yes"},
            {"action": "toggle", "record_selections": True},
        ):
            with self.subTest(value=value), self.assertRaises(SonifyError):
                background.validate_request(value)

    def test_toggle_has_valid_defaults(self):
        request = background.validate_request({"action": "toggle"})
        self.assertEqual(request["target"], "vi")
        self.assertEqual(request["source"], "auto")
        self.assertEqual(request["speed"], "2.0")

    def test_bad_json_client_does_not_prevent_next_request(self):
        controller = Orchestrator(Mock(), Mock(), Mock())
        for payload, expected in (
            (b"[]", b"error:"),
            (b"not json", b"error:"),
            (b'{"action":"status"}', b"idle"),
        ):
            client, server = socket.socketpair()
            try:
                client.sendall(payload)
                client.shutdown(socket.SHUT_WR)
                self.assertTrue(background.handle_connection(server, controller))
                self.assertTrue(client.recv(8192).startswith(expected))
            finally:
                client.close()
                server.close()

    def test_lost_response_does_not_spawn_or_retry_daemon(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            connection = Mock()
            connection.recv.return_value = b""
            factory = MagicMock()
            factory.return_value.__enter__.return_value = connection
            with (
                patch(
                    "sonify.platform.background.runtime_dir",
                    return_value=Path(temp_dir),
                ),
                patch("sonify.platform.background.socket.socket", factory),
                patch("sonify.platform.background.subprocess.Popen") as spawn,
                self.assertRaises(SonifyError),
            ):
                background.send({"action": "toggle"})
            spawn.assert_not_called()
            connection.sendall.assert_called_once()

    def test_client_reads_response_split_across_packets(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            connection = Mock()
            connection.recv.side_effect = [b"idle\nlast ", b"error: x", b""]
            factory = MagicMock()
            factory.return_value.__enter__.return_value = connection
            with (
                patch(
                    "sonify.platform.background.runtime_dir",
                    return_value=Path(temp_dir),
                ),
                patch("sonify.platform.background.socket.socket", factory),
            ):
                response = background.send({"action": "status"})
            self.assertEqual(response, "idle\nlast error: x")

    def test_stopped_status_does_not_start_daemon(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch(
                    "sonify.platform.background.runtime_dir",
                    return_value=Path(temp_dir),
                ),
                patch("sonify.platform.background.subprocess.Popen") as spawn,
            ):
                self.assertEqual(background.send({"action": "status"}), "stopped")
            spawn.assert_not_called()


class ProcessTests(unittest.TestCase):
    def test_translation_cancellation_skips_remaining_providers_and_cache(self):
        failed = Err(translator.TranslationError("request", "offline"))
        for provider in ("json", "mobile", "mymemory"):
            for response in (failed, Ok("Xin chào")):
                with self.subTest(provider=provider, response=type(response).__name__):
                    translator.clear_translation_cache()
                    cancelled = threading.Event()

                    def cancel(*_args, _event=cancelled, _response=response, **_kwargs):
                        _event.set()
                        return _response

                    with (
                        patch.object(
                            translator, "_google_trans_new", return_value=failed
                        ) as new,
                        patch.object(
                            translator, "_translate_google_mobile", return_value=failed
                        ) as mobile,
                        patch.object(
                            translator, "translate_mymemory", return_value=failed
                        ) as memory,
                        patch.object(translator, "_detect_source") as detect,
                    ):
                        {"json": new, "mobile": mobile, "mymemory": memory}[
                            provider
                        ].side_effect = cancel
                        result = translator.translate(
                            "Hello", "vi", "en", cancelled=cancelled
                        )
                    self.assertIsInstance(result, Err)
                    assert isinstance(result, Err)
                    self.assertEqual(result.error.code, "cancelled")
                    self.assertIsNone(translator._cache_get(("Hello", "en", "vi")))
                    detect.assert_not_called()
                    if provider == "json":
                        mobile.assert_not_called()
                    if provider != "mymemory":
                        memory.assert_not_called()

    def test_gtts_cancellation_stops_before_fetching_next_chunk(self):
        cancelled = threading.Event()
        fetched = []

        def chunks():
            fetched.append(1)
            cancelled.set()
            yield b"MP3"
            fetched.append(2)
            yield b"MP3"

        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch("gtts.gTTS") as factory,
                self.assertRaises(SonifyError),
            ):
                factory.return_value.stream.return_value = chunks()
                tts.synthesize_gtts(
                    "Hello", "vi", Path(temp_dir) / "audio.mp3", cancelled
                )
        self.assertEqual(fetched, [1])

    def test_invalid_timeout_does_not_start_process(self):
        for value in ("0", "-1", "nan", "inf", "bad"):
            with (
                self.subTest(value=value),
                patch.dict(os.environ, {"SONIFY_TTS_TIMEOUT": value}),
                patch("sonify.core.tts.subprocess.Popen") as spawn,
                self.assertRaises(SonifyError),
            ):
                tts.synthesize_fast_tts("Hello", "vi", Path("unused.mp3"))
            spawn.assert_not_called()

    def test_termination_escalates_for_process_ignoring_sigterm(self):
        process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "print('ready',flush=True); time.sleep(60)",
            ],
            stdout=subprocess.PIPE,
        )
        try:
            assert process.stdout is not None
            self.assertEqual(process.stdout.readline(), b"ready\n")
            stop_process(process, timeout=0.05)
            self.assertEqual(process.returncode, -signal.SIGKILL)
        finally:
            stop_process(process, timeout=0.05)
            if process.stdout:
                process.stdout.close()

    def test_fast_tts_timeout_reaps_child(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            binary = directory / "fake-tts"
            binary.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(60)\n")
            binary.chmod(0o700)
            real_popen = subprocess.Popen
            children = []

            def spawn(*args, **kwargs):
                child = real_popen(*args, **kwargs)
                children.append(child)
                return child

            with (
                patch.dict(os.environ, {"SONIFY_TTS_TIMEOUT": "0.1"}),
                patch("sonify.core.tts.subprocess.Popen", side_effect=spawn),
                self.assertRaisesRegex(SonifyError, "quá thời gian"),
            ):
                tts.synthesize_fast_tts(
                    "Hello", "vi", directory / "audio.mp3", binary=str(binary)
                )
            self.assertEqual(len(children), 1)
            self.assertIsNotNone(children[0].poll())
            self.assertTrue(children[0].stderr.closed)

    def test_cancelled_auto_does_not_start_fallback(self):
        cancelled = threading.Event()

        def fail(*_args):
            cancelled.set()
            raise RuntimeError("failed")

        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch("sonify.core.tts.synthesize_gtts", side_effect=fail),
                patch("sonify.core.tts.synthesize_piper") as piper,
                self.assertRaises(SonifyError),
            ):
                tts.synthesize(
                    "Hello", "vi", Path(temp_dir), "auto", cancelled=cancelled
                )
            piper.assert_not_called()

    def test_cancelled_translation_does_not_start_next_chunk(self):
        cancelled = threading.Event()
        translator.clear_translation_cache()

        def translate(*_args, **_kwargs):
            cancelled.set()
            return Ok("Một.")

        with (
            patch.object(translator, "GOOGLE_CHUNK_BYTES", 6),
            patch(
                "sonify.core.translator.translate_google", side_effect=translate
            ) as google,
        ):
            result = translator.translate("One. Two.", "vi", "en", cancelled=cancelled)
        self.assertIsInstance(result, Err)
        google.assert_called_once()

    def test_old_job_completion_cannot_reset_new_job(self):
        old = Job()
        old.cancelled.set()
        current = Job()
        machine = Orchestrator(Mock(), Mock(), Mock())
        machine.current = current
        machine.state = State.TRANSLATING
        machine._run(old, {"text": "old", "target": "vi", "source": "en"})
        self.assertIs(machine.current, current)
        self.assertEqual(machine.state, State.TRANSLATING)


class DiagnosticTests(unittest.TestCase):
    def test_default_playback_creates_no_player_log(self):
        diagnostics.configure_logging(False)
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "audio.mp3"
            with (
                patch(
                    "sonify.platform.audio.shutil.which", return_value="/usr/bin/mpv"
                ),
                patch("sonify.platform.audio.subprocess.Popen") as spawn,
            ):
                audio.start_playback(path)
            self.assertFalse(path.with_suffix(".player.log").exists())
            self.assertEqual(spawn.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_default_logging_creates_no_files_or_directories(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "not-created" / "sonify.log"
            with patch.dict(os.environ, {"SONIFY_LOG_FILE": str(path)}):
                self.assertIsNone(diagnostics.configure_logging())
                instrumentation.LOGGER.error("test error")
                self.assertFalse(path.parent.exists())

    def test_disabling_debug_closes_file_and_stops_writes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sonify.log"
            with patch.dict(os.environ, {"SONIFY_LOG_FILE": str(path)}):
                diagnostics.configure_logging(True)
                instrumentation.LOGGER.debug("first event")
                before = path.read_bytes()
                diagnostics.configure_logging(False)
                instrumentation.LOGGER.error("must not be written")
                self.assertEqual(path.read_bytes(), before)

    def test_log_rotation_is_bounded_across_processes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sonify.log"
            environment = dict(os.environ, SONIFY_LOG_FILE=str(path))
            code = (
                "from sonify.diagnostics import configure_logging,LOGGER; "
                "configure_logging(True); LOGGER.handlers[0].maxBytes=500; "
                "[LOGGER.info('test event %d', i) for i in range(20)]"
            )
            children = [
                subprocess.Popen(
                    [sys.executable, "-c", code],
                    env=environment,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                for _ in range(3)
            ]
            for child in children:
                _out, errors = child.communicate(timeout=5)
                self.assertEqual(child.returncode, 0, errors.decode())
                self.assertEqual(errors, b"")
            logs = [path, *path.parent.glob("sonify.log.[0-9]")]
            self.assertLessEqual(len(logs), 4)
            for log in logs:
                self.assertLessEqual(log.stat().st_size, 600)
                self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_unwritable_log_falls_back_to_stderr(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            blocker = Path(temp_dir) / "file"
            blocker.write_text("file")
            with (
                patch.dict(os.environ, {"SONIFY_LOG_FILE": str(blocker / "log")}),
                contextlib.redirect_stderr(io.StringIO()) as output,
            ):
                self.assertIsNone(diagnostics.configure_logging(debug=True))
                instrumentation.LOGGER.info("still works")
                self.assertIn("still works", output.getvalue())
                for handler in instrumentation.LOGGER.handlers[:]:
                    instrumentation.LOGGER.removeHandler(handler)
                    handler.close()
                instrumentation.LOGGER.addHandler(logging.NullHandler())

    def test_player_diagnostic_is_bounded_and_hides_urls(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "audio.mp3"
            path.with_suffix(".player.log").write_text(
                "x" * 5000 + " device failed https://example.com/?key=secret"
            )
            with self.assertLogs("sonify", level="ERROR") as logs:
                message = instrumentation.playback_error(path, 1)
            self.assertIn("mã thoát 1", message)
            self.assertIn("device failed", logs.output[0])
            self.assertNotIn("secret", logs.output[0])
            self.assertLess(len(logs.output[0]), 2200)

    def test_debug_log_has_timings_and_stack_without_text_or_url(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sonify.log"
            with patch.dict(os.environ, {"SONIFY_LOG_FILE": str(path)}):
                diagnostics.configure_logging(debug=True)
                try:
                    with instrumentation.stage("test"):
                        raise RuntimeError(
                            "private selected text https://example.com/?key=secret"
                        )
                except RuntimeError:
                    pass
                content = path.read_text()
                self.assertIn("elapsed=", content)
                self.assertIn("error=RuntimeError", content)
                self.assertIn("stack file=", content)
                self.assertNotIn("private selected text", content)
                self.assertNotIn("secret", content)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                for handler in instrumentation.LOGGER.handlers[:]:
                    instrumentation.LOGGER.removeHandler(handler)
                    handler.close()
                instrumentation.LOGGER.addHandler(logging.NullHandler())

    def test_doctor_does_not_use_selection_or_network(self):
        with (
            patch.object(sys, "argv", ["sonify", "--doctor"]),
            patch("sonify.cli.configure_logging"),
            patch("sonify.platform.background.send", return_value="stopped"),
            patch("sonify.cli.selection.selected_text") as selection,
            patch("requests.Session") as network,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            cli.main()
        self.assertIn("Daemon: stopped", output.getvalue())
        selection.assert_not_called()
        network.assert_not_called()


class DaemonIntegrationTests(unittest.TestCase):
    def test_status_exposes_failure_in_real_daemon_without_debug(self):
        children = []
        real_popen = subprocess.Popen

        def spawn(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            children.append(child)
            return child

        with tempfile.TemporaryDirectory() as temp_dir:
            log = Path(temp_dir) / "daemon.log"
            with (
                patch.dict(
                    os.environ,
                    {
                        "XDG_RUNTIME_DIR": temp_dir,
                        "SONIFY_LOG_FILE": str(log),
                        "SONIFY_DEBUG": "0",
                        "DISPLAY": "",
                        "WAYLAND_DISPLAY": "",
                        "XDG_SESSION_TYPE": "",
                    },
                ),
                patch("sonify.platform.background.subprocess.Popen", side_effect=spawn),
            ):
                try:
                    self.assertEqual(background.send({"action": "toggle"}), "started")
                    deadline = time.monotonic() + 5
                    while True:
                        status = background.send({"action": "status"})
                        if "last error:" in status or time.monotonic() >= deadline:
                            break
                        time.sleep(0.02)
                    self.assertEqual(
                        status,
                        "idle\nlast error: Không tìm thấy phiên Wayland hoặc X11.",
                    )
                    self.assertFalse(log.exists())
                finally:
                    try:
                        background.send({"action": "stop"})
                    finally:
                        for child in children:
                            stop_process(child)

    def test_sigterm_cleans_up_socket(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            environment = dict(
                os.environ,
                XDG_RUNTIME_DIR=temp_dir,
                SONIFY_LOG_FILE=str(directory / "daemon.log"),
                SONIFY_DEBUG="1",
            )
            process = subprocess.Popen(
                [sys.executable, "-m", "sonify.platform.background"],
                env=environment,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            path = directory / f"sonify-{os.getuid()}" / "control.sock"
            try:
                deadline = time.monotonic() + 5
                while not path.exists():
                    if process.poll() is not None or time.monotonic() >= deadline:
                        self.fail("Daemon did not start")
                    time.sleep(0.02)
                process.terminate()
                self.assertEqual(process.wait(timeout=5), 0)
                self.assertFalse(path.exists())
            finally:
                stop_process(process)
                if process.stderr:
                    process.stderr.close()

    def test_real_daemon_survives_invalid_json_and_stops_cleanly(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            environment = dict(
                os.environ,
                XDG_RUNTIME_DIR=temp_dir,
                SONIFY_LOG_FILE=str(directory / "daemon.log"),
                SONIFY_DEBUG="1",
            )
            process = subprocess.Popen(
                [sys.executable, "-m", "sonify.platform.background"],
                env=environment,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            path = directory / f"sonify-{os.getuid()}" / "control.sock"
            try:
                deadline = time.monotonic() + 5
                while not path.exists():
                    if process.poll() is not None or time.monotonic() >= deadline:
                        self.fail("Daemon did not start")
                    time.sleep(0.02)
                for payload in (b"[]", b"null", b"{bad json", b'{"action":"status"}'):
                    with socket.socket(
                        socket.AF_UNIX, socket.SOCK_STREAM
                    ) as connection:
                        connection.settimeout(2)
                        connection.connect(str(path))
                        connection.sendall(payload)
                        connection.shutdown(socket.SHUT_WR)
                        response = connection.recv(8192)
                    self.assertTrue(
                        response.startswith(b"error:") or response == b"idle"
                    )
                    self.assertIsNone(process.poll())
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                    connection.settimeout(2)
                    connection.connect(str(path))
                    connection.sendall(json.dumps({"action": "stop"}).encode())
                    connection.shutdown(socket.SHUT_WR)
                    self.assertEqual(connection.recv(8192), b"daemon stopped")
                self.assertEqual(process.wait(timeout=5), 0)
                self.assertFalse(path.exists())
                self.assertIn("daemon stopped", (directory / "daemon.log").read_text())
            finally:
                stop_process(process)
                if process.stderr:
                    process.stderr.close()


if __name__ == "__main__":
    unittest.main()
