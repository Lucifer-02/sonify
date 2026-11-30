import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sonify.core import translator
from sonify.core.orchestration import Job, Orchestrator, State
from sonify.core.result import Err, Ok


class StateMachineTests(unittest.TestCase):
    @patch("sonify.core.orchestration.threading.Thread")
    def test_first_press_enters_extracting(self, thread):
        machine = Orchestrator(Mock(), Mock(), Mock())
        self.assertEqual(machine.toggle({"target": "vi"}), "started")
        self.assertEqual(machine.state, State.EXTRACTING)
        thread.return_value.start.assert_called_once()

    def test_translations_share_the_orchestrator_session_pool(self):
        machine = Orchestrator(
            Mock(return_value="Hello"), Mock(), Mock(), on_error=Mock()
        )
        failure = Err(translator.TranslationError("request", "offline"))
        job = Job()
        machine.current = job
        machine.state = State.EXTRACTING
        with patch(
            "sonify.core.orchestration.translator.translate", return_value=failure
        ) as translate:
            machine._run(job, {"target": "vi", "source": "en", "text": "Hi"})
        self.assertIs(translate.call_args.kwargs["session_pool"], machine.sessions)

    def test_shutdown_closes_the_session_pool(self):
        machine = Orchestrator(Mock(), Mock(), Mock())
        with patch.object(machine.sessions, "close") as close:
            machine.shutdown()
        close.assert_called_once()

    def test_rejects_invalid_transition(self):
        machine = Orchestrator(Mock(), Mock(), Mock())
        with self.assertRaises(RuntimeError):
            machine._transition(State.PLAYING)

    def test_workflow_visits_each_state_in_order(self):
        visited = []
        player = Mock()
        player.wait.return_value = 0

        def extract(_backend):
            visited.append(machine.state)
            return "Hello"

        def translate(_text, _target, _source, **_kwargs):
            visited.append(machine.state)
            return Ok("Xin chào")

        def synthesize(
            _text,
            _target,
            _directory,
            _engine,
            _voice,
            *,
            cancelled,
            fast_tts_bin,
            fast_tts_jobs,
        ):
            visited.append(machine.state)
            self.assertEqual(_engine, "gtts")
            self.assertEqual(fast_tts_jobs, 16)
            return Path("translation.wav")

        def playback(_audio, speed):
            visited.append(machine.state)
            self.assertEqual(speed, 2.0)
            return player

        machine = Orchestrator(
            extract,
            synthesize,
            playback,
        )
        with (
            patch("sonify.core.orchestration.threading.Thread"),
            patch("sonify.core.translator.translate", side_effect=translate),
        ):
            request = {
                "target": "vi",
                "source": "en",
                "tts_engine": "gtts",
                "fast_tts_jobs": "16",
            }
            machine.toggle(request)
            job = machine.current
            assert job is not None
            machine._run(job, request)

        self.assertEqual(
            visited,
            [
                State.EXTRACTING,
                State.TRANSLATING,
                State.SYNTHESIZING,
                State.PLAYING,
            ],
        )
        self.assertEqual(machine.state, State.IDLE)

    def test_second_press_stops_player_and_enters_cancelling(self):
        machine = Orchestrator(Mock(), Mock(), Mock())
        job = Job()
        job.player = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"]
        )
        machine.current = job
        machine.state = State.PLAYING
        try:
            self.assertEqual(machine.toggle({}), "stopped")
            self.assertTrue(job.cancelled.is_set())
            self.assertIsNotNone(job.player.wait(timeout=2))
            self.assertEqual(machine.state, State.CANCELLING)
            self.assertIsNone(machine.current)
        finally:
            if job.player.poll() is None:
                job.player.kill()
                job.player.wait()

    def test_cancel_when_player_has_just_exited_does_not_stick(self):
        machine = Orchestrator(Mock(), Mock(), Mock())
        job = Job()
        job.player = Mock()
        job.player.poll.return_value = None
        job.player.terminate.side_effect = ProcessLookupError
        machine.current = job
        machine.state = State.PLAYING

        self.assertEqual(machine.toggle({}), "stopped")
        self.assertEqual(machine.state, State.CANCELLING)
        self.assertTrue(job.cancelled.is_set())

    def test_synthesis_failure_returns_to_idle(self):
        on_error = Mock()
        machine = Orchestrator(
            Mock(return_value="Hello"),
            Mock(side_effect=RuntimeError("model failed")),
            Mock(),
            on_error=on_error,
        )
        job = Job()
        machine.current = job
        machine.state = State.EXTRACTING
        with patch("sonify.core.translator.translate", return_value=Ok("Xin chào")):
            machine._run(job, {"target": "vi", "source": "en"})
        self.assertEqual(machine.state, State.IDLE)
        self.assertIsNone(machine.current)
        on_error.assert_called_once()
        self.assertEqual(on_error.call_args.args[0], job.identifier)
        self.assertEqual(str(on_error.call_args.args[1]), "model failed")

    def test_translation_failure_is_reported_to_callback(self):
        on_error = Mock()
        machine = Orchestrator(
            Mock(return_value="Hello"), Mock(), Mock(), on_error=on_error
        )
        job = Job()
        machine.current = job
        machine.state = State.EXTRACTING
        failure = translator.TranslationError("request", "failed")
        with patch("sonify.core.translator.translate", return_value=Err(failure)):
            machine._run(job, {"target": "vi", "source": "en"})
        on_error.assert_called_once_with(job.identifier, failure)
        self.assertIs(machine.last_error, failure)

    @patch("sonify.core.orchestration.threading.Thread")
    def test_new_job_clears_previous_failure(self, _thread):
        machine = Orchestrator(Mock(), Mock(), Mock())
        machine.last_error = RuntimeError("previous failure")
        machine.toggle({"target": "vi"})
        self.assertIsNone(machine.last_error)

    def test_cancelled_job_does_not_report_error(self):
        on_error = Mock()
        machine = Orchestrator(Mock(), Mock(), Mock(), on_error=on_error)
        job = Job()
        job.cancelled.set()
        machine._run(job, {})
        on_error.assert_not_called()
        self.assertIsNone(machine.last_error)

    def test_old_job_failure_does_not_report_after_cancellation(self):
        on_error = Mock()
        machine = Orchestrator(Mock(), Mock(), Mock(), on_error=on_error)
        job = Job()
        machine.current = job
        machine.state = State.EXTRACTING

        def fail_after_cancel(_backend):
            machine.stop()
            raise RuntimeError("old job failed")

        machine.extract = fail_after_cancel
        machine._run(job, {"target": "vi", "source": "en"})
        on_error.assert_not_called()

    def test_cancel_during_synthesis_skips_playback(self):
        job = Job()

        def synthesize(*_args, **_kwargs):
            self.assertEqual(machine.toggle({}), "stopped")
            return Path("translation.wav")

        playback = Mock()
        machine = Orchestrator(Mock(return_value="Hello"), synthesize, playback)
        machine.current = job
        machine.state = State.EXTRACTING
        with patch("sonify.core.translator.translate", return_value=Ok("Xin chào")):
            machine._run(job, {"target": "vi", "source": "en"})
        playback.assert_not_called()
        self.assertEqual(machine.state, State.IDLE)


if __name__ == "__main__":
    unittest.main()
