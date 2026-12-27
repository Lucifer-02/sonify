"""Selection archives stay separate, bounded, and off the playback path."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch

from sonify import cli, diagnostics
from sonify.core.processes import stop_process
from sonify.core.result import Ok
from sonify.platform import background, ipc, usage


def read_records(directory):
    return [
        json.loads(line)
        for path in sorted(directory.glob("selections-*.jsonl"))
        for line in path.read_text().splitlines()
    ]


class RecorderTests(unittest.TestCase):
    def tearDown(self):
        usage.shutdown()
        diagnostics.configure_logging(False)

    def test_disabled_recording_does_not_create_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "usage"
            with patch.dict(os.environ, {"SONIFY_USAGE_DIR": str(directory)}):
                usage.configure(False)
                self.assertFalse(usage.record_selection("Hello", "xclip"))
                self.assertIsNone(usage.stats())
                self.assertFalse(directory.exists())

    def test_full_unicode_records_duplicates_and_utc_daily_files(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "usage"
            recorder = usage.SelectionRecorder(directory, flush_interval=60)
            self.addCleanup(recorder.close)
            text = 'Xin chào\nDòng hai\t"trích dẫn" ' * 3000
            timestamps = [
                int(datetime(2026, 11, 14, 23, 59, 59, tzinfo=UTC).timestamp() * 1e9),
                int(datetime(2026, 11, 15, tzinfo=UTC).timestamp() * 1e9),
            ]
            with patch.object(usage.time, "time_ns", side_effect=timestamps):
                self.assertTrue(recorder.record(text, "wl-paste"))
                self.assertTrue(recorder.record(text, "wl-paste"))
            self.assertTrue(recorder.close())
            records = read_records(directory)
            self.assertEqual(len(records), 2)
            self.assertEqual(len({record["event_id"] for record in records}), 2)
            for record in records:
                self.assertEqual(record["schema_version"], 1)
                self.assertEqual(record["text"], text)
                self.assertEqual(record["characters"], len(text))
                self.assertEqual(record["backend"], "wl-paste")
                self.assertEqual(
                    datetime.fromisoformat(record["timestamp"]).tzinfo, UTC
                )
            for date in ("2026-11-14", "2026-11-15"):
                path = directory / f"selections-{date}.jsonl"
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(len(path.read_text().splitlines()), 1)
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            self.assertEqual(recorder.stats().written, 2)

    def test_batch_size_and_shutdown_flush_partial_batch(self):
        reached = threading.Event()
        payloads = []

        def append(_path, payload):
            payloads.append(payload)
            reached.set()

        with tempfile.TemporaryDirectory() as temp:
            with patch.object(usage.SelectionRecorder, "_append", side_effect=append):
                recorder = usage.SelectionRecorder(
                    Path(temp), batch_size=3, flush_interval=60
                )
                self.addCleanup(recorder.close)
                for value in ("one", "two", "three"):
                    self.assertTrue(recorder.record(value, "xclip"))
                self.assertTrue(reached.wait(2))
                self.assertTrue(recorder.record("four", "xclip"))
                self.assertTrue(recorder.close())
        self.assertEqual([len(payload.splitlines()) for payload in payloads], [3, 1])

    def test_partial_batch_flushes_on_interval_without_shutdown(self):
        reached = threading.Event()
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(
                usage.SelectionRecorder, "_append", side_effect=lambda *_: reached.set()
            ):
                recorder = usage.SelectionRecorder(Path(temp), flush_interval=0.01)
                try:
                    recorder.record("Hello", "xclip")
                    self.assertTrue(reached.wait(2))
                finally:
                    self.assertTrue(recorder.close())

    def test_slow_storage_bounds_count_and_bytes_without_blocking_producer(self):
        text, backend = "Hello", "xclip"
        cost = sys.getsizeof(text) + sys.getsizeof(backend) + 256
        for limits in ({"max_records": 2}, {"max_bytes": 2 * cost}):
            with self.subTest(limits=limits), tempfile.TemporaryDirectory() as temp:
                entered, release = threading.Event(), threading.Event()

                def append(*_args, _entered=entered, _release=release):
                    self.assertNotEqual(
                        threading.current_thread(), threading.main_thread()
                    )
                    _entered.set()
                    if not _release.wait(3):
                        raise TimeoutError("test storage timed out")

                with patch.object(
                    usage.SelectionRecorder, "_append", side_effect=append
                ):
                    recorder = usage.SelectionRecorder(
                        Path(temp), batch_size=1, **limits
                    )
                    try:
                        self.assertTrue(recorder.record(text, backend))
                        self.assertTrue(entered.wait(2))
                        self.assertTrue(recorder.record(text, backend))
                        self.assertFalse(recorder.record(text, backend))
                        self.assertEqual(recorder.stats().pending, 2)
                        self.assertEqual(recorder.stats().dropped, 1)
                        self.assertFalse(recorder.close(timeout=0.01))
                    finally:
                        release.set()
                        self.assertTrue(recorder.close(timeout=2))
                self.assertEqual(recorder.stats().pending, 0)
                self.assertEqual(recorder.stats().written, 2)

    def test_oversized_selection_is_counted_without_truncating_or_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "usage"
            recorder = usage.SelectionRecorder(directory, max_bytes=32)
            self.assertFalse(recorder.record("Hello", "xclip"))
            self.assertTrue(recorder.close())
            self.assertEqual(recorder.stats().dropped, 1)
            self.assertFalse(directory.exists())

    def test_storage_failure_is_counted_and_worker_continues_without_leaking_text(self):
        with tempfile.TemporaryDirectory() as temp:
            with (
                patch.object(
                    usage.SelectionRecorder,
                    "_append",
                    side_effect=[OSError("private text"), None],
                ),
                self.assertLogs("sonify", level="WARNING") as logs,
            ):
                recorder = usage.SelectionRecorder(Path(temp), batch_size=1)
                recorder.record("private text", "xclip")
                recorder.record("next event", "xclip")
                self.assertTrue(recorder.close())
            self.assertEqual(recorder.stats().failed, 1)
            self.assertEqual(recorder.stats().written, 1)
            self.assertNotIn("private text", "".join(logs.output))

    def test_failed_partial_write_rolls_back_to_complete_previous_records(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            path = directory / "selections-2026-11-15.jsonl"
            original = b'{"text":"previous"}\n'
            path.write_bytes(original)
            recorder = usage.SelectionRecorder(directory)
            real_fdopen = os.fdopen

            def fdopen(descriptor, *args, **kwargs):
                output = real_fdopen(descriptor, *args, **kwargs)
                if kwargs.get("buffering") == 0:
                    wrapper = Mock(wraps=output)
                    wrapper.__enter__ = Mock(return_value=wrapper)
                    wrapper.__exit__ = Mock(side_effect=lambda *_: output.close())

                    def fail(payload):
                        output.write(payload[:5])
                        raise OSError("disk full")

                    wrapper.write.side_effect = fail
                    return wrapper
                return output

            try:
                with patch.object(usage.os, "fdopen", side_effect=fdopen):
                    with self.assertRaises(OSError):
                        recorder._append(path, b'{"text":"new"}\n')
                self.assertEqual(path.read_bytes(), original)
            finally:
                recorder.close()

    def test_toggle_reuses_worker_and_debug_does_not_control_collection(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "usage"
            operational = Path(temp) / "sonify.log"
            with patch.dict(
                os.environ,
                {
                    "SONIFY_USAGE_DIR": str(directory),
                    "SONIFY_LOG_FILE": str(operational),
                },
            ):
                usage.configure(True)
                first_worker = usage._recorder
                diagnostics.configure_logging(True)
                usage.record_selection("first selection", "xclip")
                usage.configure(False)
                self.assertFalse(usage.record_selection("excluded selection", "xclip"))
                diagnostics.configure_logging(False)
                usage.configure(True)
                self.assertIs(usage._recorder, first_worker)
                self.assertTrue(usage.record_selection("second selection", "xclip"))
                self.assertTrue(usage.shutdown())
                self.assertEqual(
                    [r["text"] for r in read_records(directory)],
                    ["first selection", "second selection"],
                )
                self.assertNotIn("selection", operational.read_text())

    def test_concurrent_processes_append_valid_complete_json_lines(self):
        with tempfile.TemporaryDirectory() as temp:
            code = (
                "from pathlib import Path; import sys; "
                "from sonify.platform.usage import SelectionRecorder; "
                "r=SelectionRecorder(Path(sys.argv[1])); "
                "[r.record('Xin chào\\nDòng hai', 'xclip') for _ in range(32)]; "
                "assert r.close(5); assert r.stats().written == 32"
            )
            children = [
                subprocess.Popen(
                    [sys.executable, "-c", code, temp],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                for _ in range(3)
            ]
            for child in children:
                _out, errors = child.communicate(timeout=10)
                self.assertEqual(child.returncode, 0, errors.decode())
            records = read_records(Path(temp))
            self.assertEqual(len(records), 96)
            self.assertEqual(len({r["event_id"] for r in records}), 96)


class RecordingIntegrationTests(unittest.TestCase):
    def tearDown(self):
        usage.shutdown()
        diagnostics.configure_logging(False)

    def test_foreground_flag_records_selection_and_flushes_without_debug(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "usage"
            operational = Path(temp) / "sonify.log"
            with (
                patch.dict(
                    os.environ,
                    {
                        "SONIFY_USAGE_DIR": str(directory),
                        "SONIFY_LOG_FILE": str(operational),
                        "SONIFY_DEBUG": "0",
                        "SONIFY_RECORD_SELECTIONS": "0",
                    },
                ),
                patch.object(
                    sys, "argv", ["sonify", "--record-selections", "--no-play"]
                ),
                patch(
                    "sonify.platform.selection._choose_backend", return_value="xclip"
                ),
                patch(
                    "sonify.platform.selection.subprocess.run",
                    return_value=Mock(stdout="  Xin chào\nThế giới  "),
                ),
                patch("sonify.core.translator.translate", return_value=Ok("Hello")),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                cli.main()
            self.assertEqual(read_records(directory)[0]["text"], "Xin chào\nThế giới")
            self.assertFalse(operational.exists())

    def test_status_does_not_change_recording_and_reports_overflow(self):
        with tempfile.TemporaryDirectory() as temp:
            recorder = usage.SelectionRecorder(Path(temp), max_bytes=1)
            with patch.object(usage, "_recorder", recorder):
                try:
                    usage.record_selection("too big", "xclip")
                    controller = Mock()
                    controller.state.name = "IDLE"
                    controller.last_error = None
                    controller.lock = threading.Lock()
                    connection = Mock()
                    connection.recv.side_effect = [
                        b'{"action":"status","record_selections":"0"}',
                        b"",
                    ]
                    self.assertTrue(
                        background.handle_connection(connection, controller)
                    )
                    self.assertTrue(recorder.stats().enabled)
                    self.assertIn(
                        b"dropped=1 failed=0", connection.sendall.call_args.args[0]
                    )
                finally:
                    recorder.close()

    def test_daemon_records_with_debug_off_and_can_disable_via_ipc(self):
        children = []
        real_popen = subprocess.Popen

        def spawn(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            children.append(child)
            return child

        def completed_status():
            deadline = time.monotonic() + 5
            while True:
                status = ipc.send({"action": "status"})
                if status.startswith("idle\nlast error:") and "pending=0" in status:
                    return status
                if time.monotonic() >= deadline:
                    self.fail(f"Daemon did not finish: {status}")
                time.sleep(0.02)

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            directory = root / "usage"
            binary = root / "xclip"
            binary.write_text(f'#!{sys.executable}\nprint("Xin chào thế giới")\n')
            binary.chmod(0o700)
            with (
                patch.dict(
                    os.environ,
                    {
                        "XDG_RUNTIME_DIR": temp,
                        "SONIFY_USAGE_DIR": str(directory),
                        "SONIFY_LOG_FILE": str(root / "operational.log"),
                        "SONIFY_DEBUG": "0",
                        "SONIFY_FAST_TTS_BIN": str(root / "missing-tts"),
                        "SONIFY_RECORD_SELECTIONS": "0",
                        "DISPLAY": ":test",
                        "WAYLAND_DISPLAY": "",
                        "XDG_SESSION_TYPE": "x11",
                        "PATH": f"{root}:{os.environ.get('PATH', '')}",
                    },
                ),
                patch("sonify.platform.ipc.subprocess.Popen", side_effect=spawn),
            ):
                try:
                    request: dict[str, str | None] = {
                        "action": "toggle",
                        "source": "vi",
                        "target": "vi",
                        "selection_backend": "xclip",
                        "tts_engine": "fast-tts",
                        "record_selections": "1",
                    }
                    self.assertEqual(ipc.send(request), "started")
                    self.assertIn("enabled=1 pending=0 written=1", completed_status())
                    self.assertEqual(
                        ipc.send(request | {"record_selections": "0"}), "started"
                    )
                    self.assertIn("enabled=0 pending=0 written=1", completed_status())
                    self.assertFalse((root / "operational.log").exists())
                finally:
                    try:
                        ipc.send({"action": "stop"})
                    finally:
                        for child in children:
                            stop_process(child)
            self.assertEqual(
                [r["text"] for r in read_records(directory)], ["Xin chào thế giới"]
            )


if __name__ == "__main__":
    unittest.main()
