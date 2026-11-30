import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sonify.core import tts
from sonify.core.errors import SonifyError, user_message
from sonify.platform import audio, voices


class EngineTests(unittest.TestCase):
    @patch("sonify.core.tts.synthesize_gtts")
    @patch("sonify.core.tts.synthesize_piper")
    def test_piper_uses_vietnamese_piper_voice(self, piper, gtts):
        with tempfile.TemporaryDirectory() as temp_dir:
            audio = tts.synthesize("Xin chào", "vi", Path(temp_dir), "piper")
        self.assertEqual(audio.suffix, ".wav")
        self.assertEqual(piper.call_args.args[1], "vi_VN-vais1000-medium")
        gtts.assert_not_called()

    @patch("sonify.core.tts.synthesize_gtts")
    @patch("sonify.core.tts.synthesize_piper")
    def test_gtts_uses_gtts(self, piper, gtts):
        with tempfile.TemporaryDirectory() as temp_dir:
            audio = tts.synthesize("Xin chào", "vi", Path(temp_dir), "gtts")
        self.assertEqual(audio.suffix, ".mp3")
        self.assertEqual(gtts.call_args.args[:2], ("Xin chào", "vi"))
        piper.assert_not_called()
        self.assertEqual(tts.engine_from(None), "fast-tts")

    @patch(
        "sonify.core.tts.synthesize_gtts",
        side_effect=RuntimeError("network error"),
    )
    @patch("sonify.core.tts.synthesize_piper")
    def test_auto_falls_back_to_piper(self, piper, gtts):
        with tempfile.TemporaryDirectory() as temp_dir:
            audio = tts.synthesize("Xin chào", "vi", Path(temp_dir), "auto")
        self.assertEqual(audio.suffix, ".wav")
        piper.assert_called_once()
        gtts.assert_called_once()

    def test_gtts_rejects_piper_voice(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(SonifyError):
                tts.synthesize("Xin chào", "vi", Path(temp_dir), "gtts", "custom")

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
                results.append(tts.synthesize(text, "vi", directory))
            except Exception as exc:
                errors.append(exc)

        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            existing = directory / "translation.mp3"
            existing.write_text("original")
            with patch(
                "sonify.core.tts.synthesize_fast_tts", side_effect=fake_synthesis
            ):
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

    def test_fast_tts_failure_preserves_existing_output_and_removes_temporary_files(
        self,
    ):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            audio = directory / "audio.mp3"
            audio.write_bytes(b"old")
            process = Mock(returncode=0)
            process.communicate.return_value = (None, b"")
            process.poll.return_value = 0
            with (
                patch("sonify.core.tts._fast_tts_binary", return_value="fast-tts"),
                patch("sonify.core.tts.subprocess.Popen", return_value=process),
                self.assertRaisesRegex(SonifyError, "không tạo được"),
            ):
                tts.synthesize_fast_tts("private", "vi", audio)
            self.assertEqual(audio.read_bytes(), b"old")
            self.assertEqual(list(directory.iterdir()), [audio])

    def test_shown_fast_tts_error_hides_request_urls(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            process = Mock(returncode=1)
            process.communicate.return_value = (
                None,
                b"request failed: https://tts.example/?q=private-text\n",
            )
            process.poll.return_value = 1
            with (
                patch("sonify.core.tts._fast_tts_binary", return_value="fast-tts"),
                patch("sonify.core.tts.subprocess.Popen", return_value=process),
                self.assertRaises(SonifyError) as raised,
            ):
                tts.synthesize_fast_tts(
                    "private-text", "vi", Path(temp_dir) / "audio.mp3"
                )
        shown = user_message(raised.exception)
        self.assertIn("[URL]", shown)
        self.assertNotIn("private-text", shown)

    def test_failed_synthesis_cleans_reserved_output(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            with (
                patch("sonify.core.tts.synthesize_gtts", side_effect=RuntimeError),
                self.assertRaises(RuntimeError),
            ):
                tts.synthesize("Hello", "vi", directory, "gtts")
            self.assertEqual(list(directory.iterdir()), [])

    def test_jobs_validation_matches_engine_limits(self):
        for value in (0, 33, -1, True, "bad", "1.5", ""):
            with self.subTest(value=value), self.assertRaises(SonifyError):
                tts.fast_tts_jobs(value)
        for value in (1, 8, 16, 32, "16"):
            self.assertEqual(tts.fast_tts_jobs(value), int(value))

    @patch("sonify.core.tts.synthesize_fast_tts")
    def test_explicit_jobs_reaches_fast_tts(self, synthesize):
        with tempfile.TemporaryDirectory() as temp_dir:
            tts.synthesize("Hello", "vi", Path(temp_dir), fast_tts_jobs=16)
        self.assertEqual(synthesize.call_args.args[-1], 16)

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
                patch("sonify.core.tts._fast_tts_binary", return_value="fast-tts"),
                patch("sonify.core.tts.subprocess.Popen", side_effect=synthesize),
            ):
                output = tts.synthesize(translated, "vi", directory, "fast-tts")
            self.assertEqual(output.read_bytes(), b"MP3")
        self.assertIn("\n\n", translated)


if __name__ == "__main__":
    unittest.main()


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
