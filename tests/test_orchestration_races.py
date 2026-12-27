"""Deterministic cancellation tests without translation/TTS network requests."""

import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sonify.core.errors import SonifyError
from sonify.core.orchestration import Job, Orchestrator, State
from sonify.core.processes import stop_process
from sonify.core.result import Ok

REQUEST = {"text": "Hello", "target": "vi", "source": "en", "tts_engine": "piper"}


class CancellationTests(unittest.TestCase):
    def machine(self):
        player = Mock()
        player.wait.return_value = 0
        return Orchestrator(
            Mock(),
            Mock(return_value=Path("audio.wav")),
            Mock(return_value=player),
        )

    def run_job(self, machine, request=None):
        job = Job()
        machine.current = job
        machine.state = State.EXTRACTING
        worker = threading.Thread(target=machine._run, args=(job, request or REQUEST))
        machine.workers.add(worker)
        worker.start()
        self.addCleanup(worker.join, 2)
        return job, worker

    def test_cancelled_job_does_not_extract(self):
        machine = self.machine()
        job = Job()
        job.cancelled.set()
        machine._run(job, REQUEST | {"text": None})
        machine.extract.assert_not_called()
        machine.synthesize.assert_not_called()

    @patch("sonify.core.translator.translate", return_value=Ok("Xin chào"))
    def test_cancel_during_player_spawn_remains_responsive_and_reaps_child(
        self, _translate
    ):
        machine = self.machine()
        spawning, release = threading.Event(), threading.Event()
        children = []

        def spawn(*_args):
            spawning.set()
            if not release.wait(2):
                raise RuntimeError("test spawn timeout")
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"]
            )
            children.append(child)
            return child

        machine.start_playback = spawn
        _, worker = self.run_job(machine)
        try:
            self.assertTrue(spawning.wait(2))
            stopped = threading.Event()
            stopper = threading.Thread(target=lambda: (machine.stop(), stopped.set()))
            stopper.start()
            self.assertTrue(stopped.wait(1), "stop blocked on player spawn")
            stopper.join(1)
            self.assertEqual(machine.state, State.CANCELLING)
        finally:
            release.set()
            worker.join(3)
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.wait()
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].returncode)

    @patch("sonify.core.translator.translate", return_value=Ok("Xin chào"))
    def test_old_worker_cleanup_preserves_new_job_state(self, _translate):
        machine = self.machine()
        synthesizing, release = threading.Event(), threading.Event()

        def synthesize(*_args, **_kwargs):
            synthesizing.set()
            if not release.wait(2):
                raise RuntimeError("test synthesis timeout")
            return Path("audio.wav")

        machine.synthesize = synthesize
        old, worker = self.run_job(machine)
        try:
            self.assertTrue(synthesizing.wait(2))
            machine.stop()
            self.assertEqual(machine.state, State.CANCELLING)
            with patch("sonify.core.orchestration.threading.Thread"):
                self.assertEqual(machine.toggle(REQUEST), "started")
            new = machine.current
            self.assertIsNot(new, old)
            self.assertEqual(machine.state, State.EXTRACTING)
        finally:
            release.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertIs(machine.current, new)
        self.assertEqual(machine.state, State.EXTRACTING)
        machine.start_playback.assert_not_called()
        self.assertFalse(machine.cancelling)

    @patch("sonify.core.translator.translate", return_value=Ok("Xin chào"))
    def test_cancel_kills_and_reaps_player_ignoring_sigterm(self, _translate):
        machine = self.machine()
        ready = threading.Event()
        children = []

        def spawn(*_args):
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-u",
                    "-c",
                    "import signal,time; "
                    "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                    "print('ready', flush=True); time.sleep(60)",
                ],
                stdout=subprocess.PIPE,
            )
            children.append(child)
            assert child.stdout is not None
            self.assertEqual(child.stdout.readline(), b"ready\n")
            ready.set()
            return child

        machine.start_playback = spawn
        job, worker = self.run_job(machine)
        try:
            self.assertTrue(ready.wait(2))
            machine.stop()
            worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(machine.state, State.IDLE)
            self.assertFalse(machine.cancelling)
            self.assertTrue(job.cancelled.is_set())
            self.assertEqual(children[0].returncode, -9)
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.wait()
                if child.stdout is not None:
                    child.stdout.close()
            worker.join(2)

    @patch("sonify.core.translator.translate", return_value=Ok("Xin chào"))
    def test_cancel_during_early_playback_stops_player_and_synthesis(self, _translate):
        machine = self.machine()
        playing = threading.Event()
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(stop_process, child)
        machine.start_playback = Mock(return_value=child)

        def synthesize(*_args, cancelled, on_start):
            on_start(Path("audio.wav"))
            playing.set()
            if not cancelled.wait(2):
                raise RuntimeError("test cancellation timeout")
            raise SonifyError("Đã hủy tạo giọng.")

        machine.synthesize = synthesize
        _, worker = self.run_job(machine)
        self.assertTrue(playing.wait(2))
        self.assertEqual(machine.state, State.PLAYING)
        machine.stop()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertIsNotNone(child.returncode)
        self.assertEqual(machine.state, State.IDLE)
        self.assertIsNone(machine.last_error)
        machine.start_playback.assert_called_once()

    @patch("sonify.core.translator.translate", return_value=Ok("Xin chào"))
    def test_failed_early_start_is_retried_with_the_complete_file(self, _translate):
        machine = self.machine()
        player = machine.start_playback.return_value
        complete = []

        def start(_audio, _speed, event):
            complete.append(event.is_set())
            if len(complete) == 1:
                raise OSError("cannot start")
            return player

        def synthesize(*_args, on_start, **_kwargs):
            on_start(Path("audio.wav"))
            return Path("audio.wav")

        machine.start_playback, machine.synthesize = start, synthesize
        _, worker = self.run_job(machine)
        worker.join(3)
        self.assertEqual(complete, [False, True])
        self.assertEqual(machine.state, State.IDLE)
        self.assertIsNone(machine.last_error)

    def test_shutdown_rejects_new_jobs(self):
        machine = self.machine()
        machine.shutdown()
        with self.assertRaises(SonifyError):
            machine.toggle(REQUEST)
        self.assertFalse(machine.workers)

    def test_thread_start_failure_rolls_back_registration(self):
        machine = self.machine()
        with patch("sonify.core.orchestration.threading.Thread") as thread:
            thread.return_value.start.side_effect = RuntimeError("thread limit")
            with self.assertRaises(RuntimeError):
                machine.toggle(REQUEST)
        self.assertIsNone(machine.current)
        self.assertFalse(machine.workers)
        self.assertEqual(machine.state, State.IDLE)

    def test_unfinished_workers_are_bounded(self):
        machine = self.machine()
        machine.workers = {threading.Thread() for _ in range(4)}
        with self.assertRaises(SonifyError):
            machine.toggle(REQUEST)
        self.assertEqual(machine.state, State.IDLE)
        self.assertIsNone(machine.current)


if __name__ == "__main__":
    unittest.main()
