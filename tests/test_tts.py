import os
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from sonify.core import tts
from sonify.core.errors import SonifyError, user_message
from sonify.platform import audio, voices


def write_audio(_text, _language, audio, _options, _cancelled):
    audio.write_bytes(b"audio")


def engines(fakes):
    """Replace the synthesis function of the named engines."""
    return patch.dict(
        tts.BACKENDS,
        {
            name: replace(tts.BACKENDS[name], synthesize=fake)
            for name, fake in fakes.items()
        },
    )


class EngineTests(unittest.TestCase):
    def test_every_engine_is_selectable(self):
        self.assertEqual({*tts.BACKENDS, "auto"}, set(tts.ENGINES))
        self.assertEqual(tts.engine_from(None), "fast-tts")

    def test_each_engine_gets_the_same_arguments(self):
        cancelled = threading.Event()
        for engine, backend in tts.BACKENDS.items():
            options = tts.TtsOptions(engine)
            fake = Mock(side_effect=write_audio)
            with (
                self.subTest(engine=engine),
                tempfile.TemporaryDirectory() as temp_dir,
                engines({engine: fake}),
            ):
                output = tts.synthesize(
                    "Xin chào", "vi", Path(temp_dir), options, cancelled=cancelled
                )
                self.assertEqual(output.suffix, backend.suffix)
                fake.assert_called_once_with(
                    "Xin chào", "vi", output, options, cancelled
                )

    def test_failures_are_uniform_and_leave_no_output(self):
        def crash(*_args):
            raise RuntimeError("private text")

        def cancel(_text, _language, audio, _options, cancelled):
            audio.write_bytes(b"audio")
            cancelled.set()

        for fake, message in (
            (crash, "^gtts thất bại: RuntimeError$"),
            (Mock(), "^gtts không tạo được âm thanh"),
            (cancel, "^Đã hủy tạo giọng"),
        ):
            with (
                self.subTest(message=message),
                tempfile.TemporaryDirectory() as temp_dir,
                engines({"gtts": fake}),
            ):
                with self.assertRaisesRegex(SonifyError, message):
                    tts.synthesize(
                        "Xin chào",
                        "vi",
                        Path(temp_dir),
                        tts.TtsOptions("gtts"),
                        cancelled=threading.Event(),
                    )
                self.assertEqual(list(Path(temp_dir).iterdir()), [])

    def test_auto_falls_back_to_piper(self):
        gtts = Mock(side_effect=RuntimeError("network error"))
        piper = Mock(side_effect=write_audio)
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            engines({"gtts": gtts, "piper": piper}),
        ):
            output = tts.synthesize(
                "Xin chào", "vi", Path(temp_dir), tts.TtsOptions("auto")
            )
            self.assertEqual(list(Path(temp_dir).iterdir()), [output])
        self.assertEqual(output.suffix, ".wav")
        gtts.assert_called_once()
        piper.assert_called_once()

    def test_cancelled_auto_does_not_start_fallback(self):
        cancelled = threading.Event()

        def fail(*_args):
            cancelled.set()
            raise RuntimeError("failed")

        piper = Mock()
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            engines({"gtts": fail, "piper": piper}),
            self.assertRaisesRegex(SonifyError, "Đã hủy"),
        ):
            tts.synthesize(
                "Hello",
                "vi",
                Path(temp_dir),
                tts.TtsOptions("auto"),
                cancelled=cancelled,
            )
        piper.assert_not_called()

    def test_auto_reports_both_failures(self):
        failure = Mock(side_effect=RuntimeError)
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            engines({"gtts": failure, "piper": failure}),
            self.assertRaisesRegex(SonifyError, "gtts thất bại.*; piper thất bại"),
        ):
            tts.synthesize("Xin chào", "vi", Path(temp_dir), tts.TtsOptions("auto"))

    def test_voice_is_rejected_by_engines_without_voice_selection(self):
        for engine in ("fast-tts", "gtts", "auto"):
            with self.subTest(engine=engine), self.assertRaises(SonifyError):
                tts.TtsOptions(engine, "custom")
        self.assertEqual(tts.TtsOptions("piper", "custom").voice, "custom")

    def test_request_settings_override_the_daemon_environment(self):
        client = {
            "SONIFY_FAST_TTS_BIN": "bin/fast-tts",
            "SONIFY_FAST_TTS_JOBS": "16",
            "SONIFY_VOICE_DIR": "voices",
        }
        with patch.dict(os.environ, client):
            request = tts.TtsOptions("piper", "custom").to_request()
        daemon = {"SONIFY_FAST_TTS_JOBS": "2", "SONIFY_TTS_TIMEOUT": "5"}
        with (
            patch.dict(os.environ, daemon),
            patch("sonify.platform.audio.tts.synthesize") as synthesize,
        ):
            options = tts.TtsOptions.from_request(request)
            audio.synthesize("Xin chào", "vi", Path("unused"), options)
        self.assertEqual((options.engine, options.voice), ("piper", "custom"))
        self.assertEqual(
            options.settings,
            {
                "SONIFY_FAST_TTS_BIN": os.path.abspath("bin/fast-tts"),
                "SONIFY_FAST_TTS_JOBS": "16",
                "SONIFY_VOICE_DIR": os.path.abspath("voices"),
            },
        )
        self.assertEqual(
            synthesize.call_args.args[3].voice_directory, Path("voices").absolute()
        )

    @patch("sonify.platform.audio.subprocess.Popen")
    @patch(
        "sonify.platform.audio.shutil.which",
        side_effect=lambda name: "/usr/bin/ffplay" if name == "ffplay" else None,
    )
    def test_default_speed_is_passed_to_ffplay(self, _which, popen):
        with tempfile.TemporaryDirectory() as temp_dir:
            audio.start_playback(Path(temp_dir) / "sound.mp3")
        self.assertIn("atempo=2.0", popen.call_args.args[0])

    @patch("sonify.platform.audio.subprocess.Popen")
    @patch("sonify.platform.audio.shutil.which", return_value="/usr/bin/player")
    def test_prefers_mpv_when_both_players_are_available(self, _which, popen):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sound.mp3"
            audio.start_playback(path)
        self.assertEqual(
            popen.call_args.args[0],
            ["mpv", "--no-video", "--really-quiet", "--speed=2.0", str(path)],
        )

    @patch("sonify.platform.audio.subprocess.Popen")
    @patch("sonify.platform.audio.shutil.which", return_value=None)
    def test_missing_players_reports_error(self, _which, popen):
        with self.assertRaises(SonifyError):
            audio.start_playback(Path("sound.mp3"))
        popen.assert_not_called()


class FastTtsInputTests(unittest.TestCase):
    def test_simultaneous_synthesis_uses_distinct_outputs(self):
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def fake_synthesis(text, _language, path, *_args):
            barrier.wait(timeout=2)
            path.write_text(text)

        def run(text, directory):
            try:
                results.append(tts.synthesize(text, "vi", directory, tts.TtsOptions()))
            except Exception as exc:
                errors.append(exc)

        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            existing = directory / "translation.mp3"
            existing.write_text("original")
            with engines({"fast-tts": fake_synthesis}):
                threads = [
                    threading.Thread(target=run, args=(text, directory))
                    for text in ("first", "second")
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(3)
            self.assertFalse(errors)
            self.assertEqual(len(set(results)), 2)
            self.assertEqual(
                {path.read_text() for path in results}, {"first", "second"}
            )
            self.assertEqual(existing.read_text(), "original")

    def test_fast_tts_failure_leaves_no_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            process = Mock(returncode=0)
            process.communicate.return_value = (None, b"")
            process.poll.return_value = 0
            with (
                patch("sonify.core.tts.fast_tts_binary", return_value="fast-tts"),
                patch("sonify.core.tts.subprocess.Popen", return_value=process),
                self.assertRaisesRegex(SonifyError, "không tạo được"),
            ):
                tts.synthesize("private", "vi", directory, tts.TtsOptions())
            self.assertEqual(list(directory.iterdir()), [])

    def test_shown_fast_tts_error_hides_request_urls(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            process = Mock(returncode=1)
            process.communicate.return_value = (
                None,
                b"request failed: https://tts.example/?q=private-text\n",
            )
            process.poll.return_value = 1
            with (
                patch("sonify.core.tts.fast_tts_binary", return_value="fast-tts"),
                patch("sonify.core.tts.subprocess.Popen", return_value=process),
                self.assertRaises(SonifyError) as raised,
            ):
                tts.synthesize_fast_tts(
                    "private-text",
                    "vi",
                    Path(temp_dir) / "audio.mp3",
                    tts.TtsOptions(),
                )
        shown = user_message(raised.exception)
        self.assertIn("[URL]", shown)
        self.assertNotIn("private-text", shown)

    def test_jobs_validation_matches_engine_limits(self):
        for value in (0, 33, -1, "bad", "1.5", ""):
            with self.subTest(value=value), self.assertRaises(SonifyError):
                tts.fast_tts_jobs(value)
        for value in (1, 8, 16, 32, "16"):
            self.assertEqual(tts.fast_tts_jobs(value), int(value))

    def test_engine_reads_its_own_settings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            binary = directory / "fake-tts"
            binary.write_text(
                f"#!{sys.executable}\nimport sys\n"
                "options = dict(zip(sys.argv[1::2], sys.argv[2::2]))\n"
                "open(options['--output'], 'w').write(options['--jobs'])\n"
            )
            binary.chmod(0o700)
            settings = {
                "SONIFY_FAST_TTS_BIN": str(binary),
                "SONIFY_FAST_TTS_JOBS": "16",
            }
            with patch.dict(os.environ, settings):
                output = tts.synthesize("Hello", "vi", directory, tts.TtsOptions())
            self.assertEqual(output.read_text(), "16")

    def test_passes_original_text_to_engine_for_normalization_and_batching(self):
        translated = "Xin chào.\r\n\r\nĐoạn hai.\n\nĐoạn ba.\tCâu cuối."
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            process = Mock()
            process.communicate.return_value = (None, b"")
            process.poll.return_value = 0
            process.returncode = 0

            def synthesize(command, **_kwargs):
                self.assertEqual(
                    command[command.index("--jobs") + 1],
                    str(tts.DEFAULT_FAST_TTS_JOBS),
                )
                source = Path(command[command.index("--input") + 1])
                self.assertEqual(
                    source.read_bytes().decode("utf-8"),
                    translated,
                )
                Path(command[command.index("--output") + 1]).write_bytes(b"MP3")
                return process

            with (
                patch("sonify.core.tts.fast_tts_binary", return_value="fast-tts"),
                patch("sonify.core.tts.subprocess.Popen", side_effect=synthesize),
            ):
                output = tts.synthesize(translated, "vi", directory, tts.TtsOptions())
            self.assertEqual(output.read_bytes(), b"MP3")
        self.assertIn("\n\n", translated)


class VoiceDownloadTests(unittest.TestCase):
    def test_download_failure_is_user_facing_error(self):
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch("sonify.platform.voices.voice_dir", return_value=Path(temp_dir)),
            patch(
                "sonify.platform.voices.subprocess.run",
                side_effect=subprocess.CalledProcessError(2, ["python"]),
            ),
            self.assertRaisesRegex(SonifyError, "mã thoát 2"),
        ):
            voices.download_voice("vi_VN-missing-medium")


class GttsTests(unittest.TestCase):
    def test_failures_are_user_facing(self):
        offline = patch("requests.Session.send", side_effect=requests.ConnectionError)
        for language, message in (
            ("vi", "gTTS thất bại: Failed to connect"),
            ("xx", "gTTS không hỗ trợ ngôn ngữ xx"),
        ):
            with (
                self.subTest(language=language),
                tempfile.TemporaryDirectory() as temp_dir,
                offline,
                self.assertRaisesRegex(SonifyError, message),
            ):
                tts.synthesize(
                    "Hello", language, Path(temp_dir), tts.TtsOptions("gtts")
                )


class PiperTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.directory = Path(temp_dir.name)
        voices_directory = self.directory / "voices"
        voices_directory.mkdir()
        self.options = tts.TtsOptions("piper", voice_directory=voices_directory)
        self.model = Mock()
        sentence = Mock(
            sample_rate=22050,
            sample_width=2,
            sample_channels=1,
            audio_int16_bytes=b"\0\0" * 10,
        )
        self.model.synthesize.side_effect = lambda _text: iter([sentence] * 3)
        self.load = Mock(return_value=self.model)
        for patcher in (
            patch("sonify.core.tts.load_voice", self.load),
            patch(
                "sonify.core.tts.model_path",
                side_effect=lambda voice, directory: directory / voice,
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def outputs(self):
        return [path for path in self.directory.iterdir() if path.is_file()]

    def test_writes_every_sentence_with_the_default_voice(self):
        output = tts.synthesize("Xin chào", "vi", self.directory, self.options)
        with wave.open(str(output)) as audio:
            self.assertEqual(audio.getnframes(), 30)
            self.assertEqual(audio.getframerate(), 22050)
        self.assertEqual(self.load.call_args.args[0].name, "vi_VN-vais1000-medium")

    def test_text_without_speech_is_an_error(self):
        self.model.synthesize.side_effect = lambda _text: iter([])
        with self.assertRaisesRegex(SonifyError, "không tạo được âm thanh"):
            tts.synthesize("...", "vi", self.directory, self.options)
        self.assertEqual(self.outputs(), [])

    def test_cancellation_stops_before_the_next_sentence(self):
        cancelled = threading.Event()
        produced = []

        def sentences(_text):
            for number in range(3):
                produced.append(number)
                cancelled.set()
                yield Mock(sample_rate=22050, sample_width=2, sample_channels=1)

        self.model.synthesize.side_effect = sentences
        with self.assertRaisesRegex(SonifyError, "Đã hủy"):
            tts.synthesize(
                "Xin chào", "vi", self.directory, self.options, cancelled=cancelled
            )
        self.assertEqual(produced, [0])
        self.assertEqual(self.outputs(), [])
        self.assertFalse(tts._piper_lock.locked())

    def test_waiting_for_the_model_has_a_deadline(self):
        with (
            tts._piper_lock,
            patch("sonify.core.tts.PIPER_WAIT", 0.05),
            self.assertRaisesRegex(SonifyError, "Piper vẫn đang xử lý"),
        ):
            tts.synthesize("Xin chào", "vi", self.directory, self.options)
        self.load.assert_not_called()

    def test_cancellation_ends_the_wait_for_the_model(self):
        cancelled = threading.Event()
        timer = threading.Timer(0.05, cancelled.set)
        with tts._piper_lock, self.assertRaisesRegex(SonifyError, "Đã hủy"):
            timer.start()
            tts.synthesize(
                "Xin chào", "vi", self.directory, self.options, cancelled=cancelled
            )
        self.load.assert_not_called()

    def test_auto_does_not_wait_for_the_model_when_gtts_works(self):
        # A cancelled job may still hold Piper; online speech must not wait.
        with (
            tts._piper_lock,
            engines({"gtts": write_audio}),
            patch("sonify.core.tts.PIPER_WAIT", 0),
        ):
            output = tts.synthesize(
                "Xin chào", "vi", self.directory, tts.TtsOptions("auto")
            )
        self.assertEqual(output.suffix, ".mp3")


if __name__ == "__main__":
    unittest.main()
