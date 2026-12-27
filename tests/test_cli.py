import contextlib
import io
import os
import sys
import unittest
from importlib.metadata import version
from unittest.mock import patch

from sonify import cli
from sonify.core import translator, tts
from sonify.core.errors import SonifyError
from sonify.core.result import Err, Ok
from sonify.platform import selection as extract_text
from sonify.platform.hotkey import SHORTCUT_PATH, install_hotkey


class EngineCliTests(unittest.TestCase):
    def test_version_matches_package_metadata(self):
        output = io.StringIO()
        with (
            patch.object(sys, "argv", ["sonify", "--version"]),
            contextlib.redirect_stdout(output),
            self.assertRaises(SystemExit) as raised,
        ):
            cli.main()
        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(output.getvalue(), f"sonify {version('sonify')}\n")

    def test_speak_text_passes_engine_name_to_audio(self):
        for engine in ("fast-tts", "gtts", "piper", "auto"):
            with (
                self.subTest(engine=engine),
                patch.object(
                    sys,
                    "argv",
                    [
                        "sonify",
                        "--speak-text",
                        "Xin chào",
                        "--tts-engine",
                        engine,
                    ],
                ),
                patch("sonify.cli.audio.speak") as speak,
            ):
                cli.main()
                self.assertEqual(speak.call_args.args[3], tts.TtsOptions(engine))

    def test_toggle_sends_engine_name_to_daemon(self):
        with (
            patch.object(
                sys,
                "argv",
                [
                    "sonify",
                    "--toggle",
                    "--record-selections",
                    "--tts-engine",
                    "gtts",
                ],
            ),
            patch("sonify.platform.ipc.send", return_value="started") as send,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cli.main()
        request = send.call_args.args[0]
        self.assertEqual(tts.TtsOptions.from_request(request), tts.TtsOptions("gtts"))
        self.assertEqual(request["record_selections"], "1")

    def test_rejects_no_play_where_audio_is_the_purpose(self):
        for extra in (["--speak-text", "Xin chào"], ["--toggle"], ["--install-hotkey"]):
            with (
                self.subTest(extra=extra[0]),
                patch.object(sys, "argv", ["sonify", "--no-play", *extra]),
                patch("sonify.cli.audio.speak") as speak,
                patch("sonify.platform.ipc.send") as send,
                patch("sonify.cli.install_hotkey") as install,
                contextlib.redirect_stderr(io.StringIO()) as errors,
                self.assertRaises(SystemExit) as raised,
            ):
                cli.main()
            self.assertEqual(raised.exception.code, 1)
            self.assertIn("--no-play", errors.getvalue())
            speak.assert_not_called()
            send.assert_not_called()
            install.assert_not_called()

    def test_rejects_online_and_offline_as_engine_names(self):
        for name in ("online", "offline"):
            with (
                self.subTest(name=name),
                patch.object(sys, "argv", ["sonify", "--tts-engine", name]),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as raised,
            ):
                cli.main()
            self.assertEqual(raised.exception.code, 2)

    def test_has_no_options_for_a_single_engine(self):
        options = [
            option
            for action in cli.build_parser()._actions
            for option in action.option_strings
        ]
        for engine in tts.BACKENDS:
            self.assertFalse([o for o in options if engine in o], engine)

    @patch("sonify.platform.hotkey.gsettings", return_value="[]")
    def test_hotkey_persists_engine_name_and_settings(self, gsettings):
        environment = {
            "XDG_CURRENT_DESKTOP": "GNOME",
            "SONIFY_FAST_TTS_BIN": os.path.relpath(sys.executable),
            "SONIFY_FAST_TTS_JOBS": "16",
            "SONIFY_VOICE_DIR": "voices",
        }
        with (
            patch.dict(os.environ, environment),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            install_hotkey(
                "<Control><Alt>s",
                "vi",
                "auto",
                tts.TtsOptions("piper", "custom"),
                2.0,
                record_selections=True,
            )
        command_call = next(
            call
            for call in gsettings.call_args_list
            if len(call.args) >= 3 and call.args[2] == "command"
        )
        self.assertTrue(command_call.args[3].startswith("env SONIFY_"))
        self.assertIn(
            f"SONIFY_FAST_TTS_BIN={os.path.abspath(sys.executable)} ",
            command_call.args[3],
        )
        self.assertIn("SONIFY_FAST_TTS_JOBS=16 ", command_call.args[3])
        self.assertIn(
            f"SONIFY_VOICE_DIR={os.path.abspath('voices')} ", command_call.args[3]
        )
        self.assertIn("--tts-engine piper", command_call.args[3])
        self.assertIn("--voice custom", command_call.args[3])
        self.assertIn("--record-selections", command_call.args[3])

    @patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"})
    def test_hotkey_accepts_empty_gvariant_array_and_preserves_existing_bindings(self):
        existing = (
            "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/other/"
        )
        for raw, expected in (
            ("@as []", [SHORTCUT_PATH]),
            ("[]", [SHORTCUT_PATH]),
            (repr([existing]), [existing, SHORTCUT_PATH]),
        ):
            with (
                self.subTest(raw=raw),
                patch("sonify.platform.hotkey.gsettings", return_value=raw) as settings,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                install_hotkey("F3", "vi", "auto", tts.TtsOptions(), 2.0)
                self.assertEqual(
                    settings.call_args.args,
                    (
                        "set",
                        "org.gnome.settings-daemon.plugins.media-keys",
                        "custom-keybindings",
                        repr(expected),
                    ),
                )


class SelectionTests(unittest.TestCase):
    @patch.dict(os.environ, {"DISPLAY": ":1"})
    @patch("sonify.platform.selection.shutil.which", return_value="/usr/bin/xclip")
    @patch("sonify.platform.selection.subprocess.run")
    def test_reads_primary_selection_without_touching_clipboard(self, run, _which):
        run.return_value.stdout = "  Hello world  "
        self.assertEqual(extract_text.selected_text(), "Hello world")
        self.assertEqual(
            run.call_args.args[0], ["xclip", "-selection", "primary", "-out"]
        )

    @patch.dict(os.environ, {"DISPLAY": ":1"})
    @patch("sonify.platform.selection.shutil.which", return_value="/usr/bin/xclip")
    def test_invalid_utf8_selection_is_replaced_not_fatal(self, _which):
        script = "import sys; sys.stdout.buffer.write(b'caf\\xe9 ok')"
        with patch.dict(
            extract_text.COMMANDS, {"xclip": [sys.executable, "-I", "-S", "-c", script]}
        ):
            self.assertEqual(extract_text.selected_text(), "caf\ufffd ok")

    @patch.dict(os.environ, {"DISPLAY": ":1"})
    @patch("sonify.platform.selection.shutil.which", return_value="/usr/bin/xclip")
    @patch("sonify.platform.selection.subprocess.run")
    def test_rejects_empty_selection(self, run, _which):
        run.return_value.stdout = "  "
        with self.assertRaises(SonifyError):
            extract_text.selected_text()


class TranslationTests(unittest.TestCase):
    def setUp(self):
        translator.clear_translation_cache()

    def test_splits_long_text_without_losing_words(self):
        value = "one two three four"
        self.assertEqual(
            translator.split_text(value, limit=9), Ok(["one two", "three", "four"])
        )

    def test_rejects_oversized_word(self):
        result = translator.split_text("a" * 11, limit=10)
        self.assertIsInstance(result, Err)

    def test_splits_multibyte_text_by_utf8_size(self):
        self.assertEqual(
            translator.split_text("chào bạn", limit=6), Ok(["chào", "bạn"])
        )

    @patch("sonify.core.translator.translate_mymemory")
    @patch("sonify.core.translator.translate_google", return_value=Ok("Xin chào"))
    def test_uses_google_primary_translator(self, google, memory):
        self.assertEqual(translator.translate("Hello", "vi", "en"), Ok("Xin chào"))
        self.assertEqual(google.call_args.args, ("Hello", "en", "vi"))
        memory.assert_not_called()

    @patch("sonify.core.translator.translate_mymemory", return_value=Ok("Xin chào"))
    @patch(
        "sonify.core.translator.translate_google",
        return_value=Err(translator.TranslationError("request", "unavailable")),
    )
    def test_falls_back_when_primary_fails(self, google, memory):
        self.assertEqual(translator.translate("Hello", "vi", "en"), Ok("Xin chào"))
        self.assertEqual(memory.call_args.args, ("Hello", "en", "vi"))

    @patch("requests.get")
    def test_mymemory_checks_response_status_and_timeout(self, get):
        get.return_value.json.return_value = {
            "responseStatus": 403,
            "responseDetails": "quota exceeded",
        }
        result = translator.translate_mymemory("Hello", "en", "vi")
        self.assertIsInstance(result, Err)
        assert isinstance(result, Err)
        self.assertIn("quota exceeded", result.error.message)
        self.assertEqual(get.call_args.kwargs["timeout"], (5, 15))

    @patch("requests.get")
    def test_google_extracts_translation_with_timeout(self, get):
        get.return_value.text = '<div class="result-container">Xin chào</div>'
        self.assertEqual(
            translator.translate_google("Hello", "en", "vi"), Ok("Xin chào")
        )
        self.assertEqual(get.call_args.kwargs["timeout"], (5, 15))


if __name__ == "__main__":
    unittest.main()
